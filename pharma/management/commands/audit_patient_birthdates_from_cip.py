from datetime import date

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from pharma.models import Pacientes


def birth_date_from_cip(cip, today=None):
    """Return the birth date encoded in a 16-character CIP, or None if invalid.

    Positions 5--10 (zero-based indexes 4--9) contain YYMMDD.  For female
    patients the day is encoded as DD + 40, so it is normalised before the
    date is validated.
    """
    cip = (cip or "").strip()
    if len(cip) != 16:
        return None

    encoded_date = cip[4:10]
    if not encoded_date.isdigit():
        return None

    year_part = int(encoded_date[:2])
    month = int(encoded_date[2:4])
    encoded_day = int(encoded_date[4:6])
    day = encoded_day - 40 if encoded_day > 39 else encoded_day
    today = today or date.today()
    year = 1900 + year_part if year_part > today.year % 100 else 2000 + year_part

    try:
        return date(year, month, day)
    except ValueError:
        return None


class Command(BaseCommand):
    help = (
        "Comprueba las fechas de nacimiento de los pacientes de una empresa "
        "frente al CIP. Por defecto solo informa; use --apply para corregirlas."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--owner",
            required=True,
            help="ID, usuario o correo del propietario/empresa de los pacientes",
        )
        parser.add_argument(
            "--apply",
            action="store_true",
            help="Guarda las fechas corregidas. Sin esta opción es una simulación.",
        )
        parser.add_argument(
            "--include-deleted",
            action="store_true",
            help="Incluye pacientes marcados como borrados.",
        )

    def get_owner(self, value):
        user_model = get_user_model()
        try:
            owner = user_model.objects.filter(pk=int(value)).first()
        except (TypeError, ValueError):
            owner = None
        return owner or user_model.objects.filter(username=value).first() or user_model.objects.filter(email__iexact=value).first()

    def handle(self, *args, **options):
        owner = self.get_owner(options["owner"])
        if owner is None:
            raise CommandError("No existe ninguna empresa/usuario para --owner=%s." % options["owner"])

        patients = Pacientes.objects.filter(id_user=owner)
        if not options["include_deleted"]:
            patients = patients.filter(borrado=False)

        checked = invalid_cip = mismatches = updated = 0
        changes = []
        for patient in patients.iterator():
            expected_date = birth_date_from_cip(patient.cip)
            if expected_date is None:
                invalid_cip += 1
                continue

            checked += 1
            if patient.fecha_nacimiento == expected_date:
                continue

            mismatches += 1
            changes.append((patient, expected_date))

        for patient, expected_date in changes:
            self.stdout.write(
                "Paciente id={id}, CIP={cip}: {old} -> {new}".format(
                    id=patient.pk,
                    cip=patient.cip,
                    old=patient.fecha_nacimiento or "(sin fecha)",
                    new=expected_date,
                )
            )

        if options["apply"]:
            with transaction.atomic():
                for patient, expected_date in changes:
                    patient.fecha_nacimiento = expected_date
                    patient.save(update_fields=["fecha_nacimiento"])
                    updated += 1
            self.stdout.write(self.style.SUCCESS("Fechas corregidas: %s." % updated))
        else:
            self.stdout.write(self.style.WARNING("Simulación: no se ha modificado ningún paciente. Use --apply para confirmar."))

        self.stdout.write(
            "Empresa/usuario: {owner} (id={owner_id}). CIP válidos comprobados: {checked}. "
            "CIP no válidos/no compatibles: {invalid}. Fechas distintas: {mismatches}.".format(
                owner=owner.get_username(),
                owner_id=owner.pk,
                checked=checked,
                invalid=invalid_cip,
                mismatches=mismatches,
            )
        )
