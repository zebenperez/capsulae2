from datetime import date
from io import StringIO

from django.contrib.auth.models import User
from django.core.management import call_command
from django.test import TestCase

from .management.commands.audit_patient_birthdates_from_cip import birth_date_from_cip
from .models import Pacientes


class AuditPatientBirthdatesFromCipCommandTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user(username="farmacia-audit")
        self.other_owner = User.objects.create_user(username="otra-farmacia")
        self.patient = Pacientes.objects.create(
            n_orden="1",
            n_historial="AUDIT001",
            cip="ABCD080514XXXXXX",
            fecha_nacimiento=date(1908, 5, 14),
            sexo="H",
            id_user=self.owner,
        )
        self.other_patient = Pacientes.objects.create(
            n_orden="2",
            n_historial="AUDIT002",
            cip="ABCD080514XXXXXX",
            fecha_nacimiento=date(1908, 5, 14),
            sexo="H",
            id_user=self.other_owner,
        )

    def test_decodes_century_and_female_day_offset(self):
        self.assertEqual(birth_date_from_cip("ABCD080514XXXXXX", today=date(2026, 11, 3)), date(2008, 5, 14))
        self.assertEqual(birth_date_from_cip("ABCD080554XXXXXX", today=date(2026, 11, 3)), date(2008, 5, 14))
        self.assertIsNone(birth_date_from_cip("ABCD081332XXXXXX", today=date(2026, 11, 3)))

    def test_dry_run_reports_but_does_not_change_birthdate(self):
        output = StringIO()
        call_command("audit_patient_birthdates_from_cip", owner="farmacia-audit", stdout=output)

        self.patient.refresh_from_db()
        self.assertEqual(self.patient.fecha_nacimiento, date(1908, 5, 14))
        self.assertIn("1908-05-14 -> 2008-05-14", output.getvalue())
        self.assertIn("Simulación", output.getvalue())

    def test_apply_only_corrects_patients_belonging_to_owner(self):
        call_command("audit_patient_birthdates_from_cip", owner=str(self.owner.pk), apply=True, stdout=StringIO())

        self.patient.refresh_from_db()
        self.other_patient.refresh_from_db()
        self.assertEqual(self.patient.fecha_nacimiento, date(2008, 5, 14))
        self.assertEqual(self.other_patient.fecha_nacimiento, date(1908, 5, 14))
