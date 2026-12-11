import shutil
import tarfile
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory

from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.db import DEFAULT_DB_ALIAS, connections, transaction
from django.utils.dateparse import parse_datetime

from account.models import Company
from store.management.commands.import_tpv_sales import company_mapping, read_rows
from store.models import Price, Product


PRODUCT_COLUMNS = ("company_id", "code", "name")
COST_COLUMNS = ("product_id", "from_date", "min_units", "pvp")
EARLIEST = datetime.min.replace(tzinfo=timezone.utc)


def read_export(path):
    required = {"store_product.csv", "store_costprice.csv"}
    try:
        with TemporaryDirectory() as directory, tarfile.open(path, "r|gz") as archive:
            found = set()
            for member in archive:
                name = PurePosixPath(member.name)
                if len(name.parts) != 1 or name.name not in required:
                    continue
                if not member.isfile() or name.name in found:
                    raise CommandError(f"El paquete contiene una entrada inválida o repetida para {name}.")
                with archive.extractfile(member) as source, (Path(directory) / name.name).open("xb") as target:
                    shutil.copyfileobj(source, target)
                found.add(name.name)

            if required - found:
                raise CommandError(f"Faltan CSV en el paquete: {', '.join(sorted(required - found))}.")
            return (
                read_rows(Path(directory) / "store_product.csv", PRODUCT_COLUMNS),
                read_rows(Path(directory) / "store_costprice.csv", COST_COLUMNS),
            )
    except (OSError, EOFError, tarfile.TarError) as error:
        raise CommandError(f"No se pudo leer el paquete {path}: {error}") from error


def latest_costs(rows, product_ids, cutoff):
    latest = {}
    for row in rows.values():
        product_id = row["product_id"]
        if not product_id:
            continue
        if product_id not in product_ids:
            raise CommandError(f"El coste de origen {row['id']} referencia un producto ausente: {product_id}.")
        try:
            start = parse_datetime(row["from_date"]) if row["from_date"] else None
            if row["from_date"] and (start is None or start.utcoffset() is None):
                raise ValueError("Invalid date")
            minimum = int(row["min_units"])
        except ValueError as error:
            raise CommandError(f"Fecha o unidades inválidas en el coste de origen {row['id']}.") from error
        if minimum > 1 or (start is not None and start > cutoff):
            continue

        # A previous cost remains useful as the last known cost after expiry.
        date_key = start or EARLIEST
        previous = latest.get(product_id)
        if previous is None or date_key > previous[0]:
            latest[product_id] = (date_key, [row["pvp"]])
        elif date_key == previous[0]:
            previous[1].append(row["pvp"])

    field = Price._meta.get_field("amount")
    costs = {}
    unresolved = set()
    for product_id, (date_key, amounts) in latest.items():
        try:
            values = {field.clean(amount, None) for amount in amounts}
        except ValidationError:
            unresolved.add(product_id)
            continue
        if len(values) != 1 or min(values) < 0:
            unresolved.add(product_id)
            continue
        costs[product_id] = (values.pop(), None if date_key == EARLIEST else date_key)
    return costs, unresolved


def normalized_code(value):
    return value.strip().casefold()


def normalized_name(value):
    return " ".join(value.casefold().split())


def plan_costs(source, costs, mapping, destination, existing):
    by_code = defaultdict(list)
    for row in destination:
        by_code[row["company_id"], normalized_code(row["code"])].append(row)
    source_counts = Counter((mapping[row["company_id"]], normalized_code(row["code"])) for row in source.values())
    plan = []
    skipped = Counter()
    for product_id, (amount, date) in costs.items():
        row = source[product_id]
        key = mapping[row["company_id"]], normalized_code(row["code"])
        candidates = by_code[key]
        if not key[1] or source_counts[key] != 1 or len(candidates) > 1:
            skipped["correspondencia por revisar"] += 1
        elif not candidates:
            skipped["producto ausente en destino"] += 1
        elif not normalized_name(row["name"]) or normalized_name(row["name"]) != normalized_name(candidates[0]["name"]):
            skipped["correspondencia por revisar"] += 1
        elif candidates[0]["id"] in existing:
            skipped["coste existente conservado"] += 1
        else:
            plan.append((candidates[0], amount, date))
    return plan, skipped


def save_costs(plan, products, prices, database):
    product_ids = {row["id"] for row, _, _ in plan}
    with transaction.atomic(using=database):
        locked = {
            row["id"]: row
            for row in products.filter(pk__in=product_ids).order_by("pk").select_for_update().values("id", *PRODUCT_COLUMNS)
        }
        existing = set(
            prices.filter(product_id__in=product_ids, sale=False)
            .select_for_update()
            .values_list("product_id", flat=True)
        )
        pending = [
            Price(product_id=row["id"], sale=False, amount=amount, date=date)
            for row, amount, date in plan
            if locked.get(row["id"]) == row and row["id"] not in existing
        ]
        prices.bulk_create(pending, batch_size=500)
    return pending


class Command(BaseCommand):
    help = "Recupera el último coste conocido de productos sin coste desde un paquete de exportación de Almacén."

    def add_arguments(self, parser):
        parser.add_argument("archive", help="Paquete datos_store.tar.gz")
        parser.add_argument("--company", action="append", default=[], metavar="ORIGEN=DESTINO")
        parser.add_argument("--database", choices=tuple(connections), default=DEFAULT_DB_ALIAS)
        parser.add_argument("--apply", action="store_true", help="Guarda los costes faltantes. Por defecto simula.")

    def handle(self, *args, **options):
        source, rows = read_export(options["archive"])
        source_companies = {row["company_id"] for row in source.values()}
        if not source_companies or any(
            not company_id.isascii() or not company_id.isdecimal() or company_id.startswith("0")
            for company_id in source_companies
        ):
            raise CommandError("El CSV de productos debe contener IDs de empresa válidos.")
        mapping, assumed = company_mapping(options["company"], source_companies, options["apply"])
        costs, unresolved = latest_costs(rows, source.keys(), datetime.now(timezone.utc))

        database = options["database"]
        companies = set(Company.objects.using(database).filter(pk__in=mapping.values()).values_list("pk", flat=True))
        if set(mapping.values()) - companies:
            raise CommandError("Hay empresas de destino inexistentes en la correspondencia indicada.")
        products = Product.objects.using(database).filter(company_id__in=companies)
        prices = Price.objects.using(database)
        existing = set(prices.filter(product__company_id__in=companies, sale=False).values_list("product_id", flat=True))
        plan, skipped = plan_costs(source, costs, mapping, products.values("id", *PRODUCT_COLUMNS), existing)
        if assumed:
            self.stdout.write("Las correspondencias por ID sin --company son supuestos de la simulación.")
        self.stdout.write(f"Costes faltantes con correspondencia verificada: {len(plan)}.")
        for reason, count in sorted(skipped.items()):
            self.stdout.write(f"{count} con {reason}.")
        if unresolved:
            self.stdout.write(f"{len(unresolved)} costes con importes incompatibles en la fecha más reciente.")

        if options["apply"]:
            saved = save_costs(plan, products, prices, database)
            self.stdout.write(self.style.SUCCESS(f"Costes añadidos: {len(saved)}."))
            if len(saved) != len(plan):
                self.stdout.write("Se omitieron fichas que cambiaron durante la carga.")
        else:
            self.stdout.write("Simulación finalizada. Usa --apply para guardar.")
