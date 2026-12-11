import csv
import re
from collections import Counter, defaultdict
from contextlib import nullcontext

from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.db import DEFAULT_DB_ALIAS, connections, transaction
from django.utils import timezone

from account.models import Company
from store.models import Invoice, InvoiceLine


INVOICE_FIELDS = (
    "hashinv", "number", "typeinv", "date", "payment_date", "cash", "paid",
    "regulated", "paid_amount", "diff_amount", "client_name", "client_dni", "client_addr",
)
LINE_FIELDS = ("units", "unit_price", "discount", "discount_percent", "tax")
BOOLEAN_FIELDS = {"cash", "paid", "regulated"}
DATE_FIELDS = {"date", "payment_date"}
PAYMENT_AMOUNTS = {"paid_amount", "diff_amount"}
BATCH_SIZE = 500


def read_rows(path, required_fields):
    try:
        with open(path, encoding="utf-8-sig", newline="") as file:
            reader = csv.DictReader(file, strict=True)
            names = reader.fieldnames or []
            if len(names) != len(set(names)) or not {"id", *required_fields}.issubset(names):
                raise CommandError(f"{path}: cabecera CSV incorrecta.")

            rows = {}
            for row in reader:
                key = row.get("id")
                if None in row or None in row.values() or not re.fullmatch(r"[1-9][0-9]*", key or ""):
                    raise CommandError(f"{path}: fila CSV inválida (línea {reader.line_num}).")
                if key in rows:
                    raise CommandError(f"{path}: ID de origen duplicado {key}.")
                rows[key] = row
            return rows
    except (OSError, UnicodeError, csv.Error) as exc:
        raise CommandError(f"No se pudo leer {path}: {exc}") from exc


def field_value(model, name, raw):
    field = model._meta.get_field(name)
    if name in PAYMENT_AMOUNTS and raw == "NaN":
        return None
    if name in DATE_FIELDS and not raw:
        return None
    if name in BOOLEAN_FIELDS:
        if raw not in {"t", "f"}:
            raise ValidationError("Se esperaba t o f.")
        raw = raw == "t"
    value = field.to_python(raw)
    if name in DATE_FIELDS and timezone.is_naive(value):
        raise ValidationError("La fecha debe incluir su zona horaria.")
    field.run_validators(value)
    return value


def model_values(model, row, names):
    values = {}
    for name in names:
        try:
            values[name] = field_value(model, name, row[name])
        except (TypeError, ValueError, ValidationError) as exc:
            raise CommandError(f"{model._meta.label} de origen {row['id']}: campo {name} inválido.") from exc
    return values


def reference(rows, row, field):
    key = row[field]
    if not key:
        return {}
    if key not in rows:
        raise CommandError(f"El registro de origen {row['id']} apunta a {field}={key}, ausente en los CSV.")
    return rows[key]


def company_mapping(mappings, source_ids, apply):
    result = {}
    for mapping in mappings:
        if not re.fullmatch(r"[1-9][0-9]*=[1-9][0-9]*", mapping):
            raise CommandError("Indica cada empresa con --company ORIGEN=DESTINO (IDs numéricos).")
        source, target = mapping.split("=")
        if source not in source_ids or source in result:
            raise CommandError(f"Empresa de origen desconocida o repetida: {source}.")
        result[source] = int(target)
    missing = source_ids - result.keys()
    if apply and missing:
        raise CommandError(f"Falta confirmar el destino de las empresas de origen {', '.join(sorted(missing))}.")
    for source in missing:
        result[source] = int(source)
    return result, missing


def prepare_sales(options):
    invoices = read_rows(options["invoices"], (*INVOICE_FIELDS, "company_id", "client_id"))
    lines = read_rows(options["lines"], (*LINE_FIELDS, "invoice_id", "product_id"))
    products = read_rows(options["products"], ("name", "code", "company_id"))
    clients = read_rows(options["clients"], ("code", "company_id"))
    sales = {key: row for key, row in invoices.items() if row["typeinv"] == "TPV"}
    source_ids = {row["company_id"] for row in sales.values()}
    if not sales or not all(re.fullmatch(r"[1-9][0-9]*", source) for source in source_ids):
        raise CommandError("El CSV debe contener ventas TPV con una empresa de origen válida.")
    mapping, assumed = company_mapping(options["company"], source_ids, options["apply"])

    store = {}
    invoice_keys = set()
    line_items = defaultdict(list)
    cross_company_clients = cross_company_products = 0
    for key, row in sales.items():
        data = model_values(Invoice, row, INVOICE_FIELDS)
        hash_key = data["hashinv"].casefold()
        if not re.fullmatch(r"[-a-zA-Z0-9_]+", data["hashinv"]) or hash_key in invoice_keys:
            raise CommandError(f"Identificador de impresión inválido o duplicado en la factura de origen {key}.")
        invoice_keys.add(hash_key)
        client = reference(clients, row, "client_id")
        cross_company_clients += bool(client and row["company_id"] != client["company_id"])
        data.update(company_id=mapping[row["company_id"]], client_id=None)
        data["client_code"] = model_values(Invoice, {**row, "client_code": client.get("code", "")}, ("client_code",))["client_code"]
        store[key] = data

    for line in lines.values():
        invoice_key = line["invoice_id"]
        invoice = reference(invoices, line, "invoice_id")
        if not invoice:
            raise CommandError(f"La línea de origen {line['id']} carece de una factura.")
        if invoice_key not in store:
            continue
        product = reference(products, line, "product_id")
        cross_company_products += bool(product and invoice["company_id"] != product["company_id"])
        values = model_values(InvoiceLine, {**line, "product_name": product.get("name", "")}, (*LINE_FIELDS, "product_name"))
        values.update(product_id=None, delivery_note_id=None)
        line_items[invoice_key].append((not product, product.get("code", ""), int(line["id"]), values))

    prepared = {
        data["hashinv"].casefold(): (data, [line[-1] for line in sorted(line_items[key])])
        for key, data in store.items()
    }
    return prepared, mapping, assumed, len(invoices) - len(sales), cross_company_clients, cross_company_products


def batches(values):
    for i in range(0, len(values), BATCH_SIZE):
        yield values[i:i + BATCH_SIZE]


def matching_invoices(queryset, hashes):
    for batch in batches(hashes):
        yield from queryset.filter(hashinv__in=batch).values_list("pk", "hashinv")


def line_values(rows, fields):
    return Counter(tuple(row[field] for field in fields) for row in rows)


def pending_sales(sales, invoices, lines):
    pending = sales.copy()
    hashes = [invoice["hashinv"] for invoice, _ in sales.values()]
    matches = list(matching_invoices(invoices, hashes))
    invoice_fields = tuple(next(iter(sales.values()))[0])
    item_fields = (*LINE_FIELDS, "product_name", "product_id", "delivery_note_id")
    for batch in batches(matches):
        ids = [pk for pk, _ in batch]
        stored = {row.pop("id"): row for row in invoices.filter(pk__in=ids).values("id", *invoice_fields)}
        stored_items = defaultdict(list)
        for row in lines.filter(invoice_id__in=ids).order_by().values("invoice_id", *item_fields):
            stored_items[row["invoice_id"]].append(row)
        for pk, stored_hash in batch:
            source = pending.pop(stored_hash.casefold(), None)
            if source is None:
                raise CommandError(f"El identificador de impresión de la factura de destino {pk} está duplicado.")
            invoice, items = source
            if stored[pk] != invoice or line_values(stored_items[pk], item_fields) != line_values(items, item_fields):
                raise CommandError(f"La factura de destino {pk} comparte identificador con una venta de origen distinta.")
    return pending


class Command(BaseCommand):
    help = "Valida o importa un histórico CSV de ventas del TPV con sus datos de impresión."

    def add_arguments(self, parser):
        parser.add_argument("invoices", help="CSV store_invoice")
        parser.add_argument("lines", help="CSV store_invoiceline")
        parser.add_argument("products", help="CSV store_product")
        parser.add_argument("clients", help="CSV store_client")
        parser.add_argument("--company", action="append", default=[], metavar="ORIGEN=DESTINO")
        parser.add_argument("--database", choices=tuple(connections), default=DEFAULT_DB_ALIAS)
        parser.add_argument("--apply", action="store_true", help="Guarda el histórico después de validarlo.")

    def handle(self, *args, **options):
        sales, mapping, assumed, excluded, foreign_clients, foreign_products = prepare_sales(options)
        number_counts = Counter((invoice["company_id"], invoice["number"]) for invoice, _ in sales.values())
        unknown_amounts = sum(any(invoice[field] is None for field in PAYMENT_AMOUNTS) for invoice, _ in sales.values())
        company_summary = ", ".join(f"{source} → {target}" for source, target in sorted(mapping.items()))
        self.stdout.write(f"Empresas de origen → destino: {company_summary}.")
        if assumed:
            self.stdout.write("Las correspondencias por ID sin --company son supuestos de la simulación.")
        self.stdout.write(
            f"{len(sales)} ventas y {sum(len(lines) for _, lines in sales.values())} líneas. "
            f"{excluded} registros de otros tipos. {unknown_amounts} ventas con importes sin dato. "
            f"{sum(count > 1 for count in number_counts.values())} números repetidos en el lote."
        )
        if foreign_clients or foreign_products:
            self.stdout.write(
                f"Se conservan como texto las referencias de otra empresa "
                f"({foreign_clients} de cliente y {foreign_products} de producto)."
            )

        alias = options["database"]
        apply = options["apply"]
        companies = Company.objects.using(alias).filter(pk__in=mapping.values()).order_by("pk")
        invoices = Invoice.objects.using(alias)
        lines = InvoiceLine.objects.using(alias)
        with transaction.atomic(using=alias) if apply else nullcontext():
            if apply:
                companies = companies.select_for_update()
            missing = set(mapping.values()) - set(companies.values_list("pk", flat=True))
            if missing:
                raise CommandError(f"Empresas inexistentes en el destino: {', '.join(map(str, sorted(missing)))}.")

            pending = pending_sales(sales, invoices, lines)
            count = len(pending)
            self.stdout.write(f"{len(sales) - count} ventas ya importadas y verificadas. {count} ventas nuevas.")
            if apply and pending:
                invoices.bulk_create([Invoice(**invoice) for invoice, _ in pending.values()], batch_size=BATCH_SIZE)
                new_hashes = [invoice["hashinv"] for invoice, _ in pending.values()]
                invoice_ids = {key.casefold(): pk for pk, key in matching_invoices(invoices, new_hashes)}
                lines.bulk_create([
                    InvoiceLine(invoice_id=invoice_ids[key], **line)
                    for key, (_, items) in pending.items()
                    for line in items
                ], batch_size=BATCH_SIZE)

        if apply:
            self.stdout.write(self.style.SUCCESS(f"Histórico guardado. {count} ventas añadidas."))
        else:
            self.stdout.write(self.style.SUCCESS("Simulación finalizada. Usa --apply para guardar."))
