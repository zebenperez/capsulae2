import csv
from datetime import date
from io import StringIO
from unittest.mock import patch

from django.test import TestCase
from django.contrib.auth.models import Group, User
from django.urls import reverse
from django.test.client import RequestFactory

from account.models import Company
from lopd.models import LOPDConsents
from pharma.models import Etnia, Pacientes, Paises, PatientOrigin, PatientShared
from pharma.views import get_patients2


class OperationalHomeTests(TestCase):
    def test_index2_is_available_without_replacing_the_existing_home(self):
        user = User.objects.create_superuser('index2-admin', 'index2@example.test', 'password')
        self.client.force_login(user)

        response = self.client.get(reverse('pharma-index2'))

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'index2.html')
        self.assertEqual(reverse('pharma-index'), '/pharma/index/')


class Patients2SharedPatientsTests(TestCase):
    def setUp(self):
        self.factory = RequestFactory()
        self.receiving_manager = User.objects.create_user('receiving-manager')
        self.receiving_company = Company.objects.create(
            code='RECEIVING', name='Receiving pharmacy', manager=self.receiving_manager,
        )
        self.sending_manager = User.objects.create_user('sending-manager')
        self.sending_company = Company.objects.create(
            code='SENDING', name='Sending pharmacy', manager=self.sending_manager,
        )

    def patient(self, owner, name, **fields):
        return Pacientes.objects.create(
            id_user=owner, n_orden='1', nombre=name, apellido='Patient', sexo='X', **fields,
        )

    def request_for(self, user):
        request = self.factory.get('/pharma/patients2/')
        request.user = user
        request.session = {}
        return request

    def test_includes_patients_shared_with_the_current_company_manager(self):
        shared_patient = self.patient(self.sending_manager, 'Shared')
        PatientShared.objects.create(patient=shared_patient, user=self.receiving_manager)

        items, total = get_patients2(self.request_for(self.receiving_manager))

        self.assertEqual(total, 1)
        self.assertEqual(list(items), [shared_patient])

    def test_does_not_expose_patients_shared_with_another_company(self):
        other_manager = User.objects.create_user('other-manager')
        other_company = Company.objects.create(
            code='OTHER', name='Other pharmacy', manager=other_manager,
        )
        private_patient = self.patient(self.sending_manager, 'Private')
        PatientShared.objects.create(patient=private_patient, user=other_company.manager)

        items, total = get_patients2(self.request_for(self.receiving_manager))

        self.assertEqual(total, 0)
        self.assertEqual(list(items), [])

    @patch('capsulae2.decorators.check_user_payment', return_value=True)
    def test_csv_exports_all_visible_search_matches_in_list_order(self, payment_check):
        employee = User.objects.create_user('receiving-employee')
        employee.groups.add(Group.objects.get_or_create(name='employee')[0])
        self.receiving_company.users.add(employee)
        self.client.force_login(employee)

        local_patient = self.patient(
            employee, 'Ángela', nif='123', cip='CIP-1',
            fecha_nacimiento=date(1990, 5, 10), email='test@example.test',
            observaciones='Primera línea, con coma\nSegunda línea',
        )
        country = Paises.objects.create(id_idioma=1, nombre='España', x=0, y=0)
        ethnicity = Etnia.objects.create(name='Etnia de prueba')
        PatientOrigin.objects.create(patient=local_patient, nationality='Española', country=country, etnia=ethnicity)

        shared = self.patient(self.sending_manager, 'Beatriz', nif='123', cip='CIP-2', observaciones='=1+1')
        PatientShared.objects.create(patient=shared, user=self.receiving_manager)
        PatientShared.objects.create(patient=shared, user=self.receiving_manager)
        self.patient(self.sending_manager, 'Privado', nif='123', cip='CIP-3')
        self.patient(self.receiving_manager, 'Inactivo', nif='123', cip='CIP-4', activo=False)
        self.patient(self.receiving_manager, 'Otro NIF', nif='456', cip='CIP-5')
        signed = self.patient(self.receiving_manager, 'Firmado', nif='123', cip='CIP-6')
        LOPDConsents.objects.create(paciente=signed, document='test.pdf')

        self.client.get(reverse('patients2-search'), {'s_name': 'Patient', 's_nif': '123', 's_cip': 'CIP-', 's_lopd': '0'})
        self.client.get(reverse('patients2-page-rows', args=[1, 1]))
        listing = self.client.get(reverse('patients2'), {'sort': 'cip', 'direction': 'desc'})
        export_url = reverse('patients2-export-csv')
        self.assertContains(listing, export_url)
        self.assertEqual(len(listing.context['items']), 1)

        response = self.client.get(export_url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Disposition'], 'attachment; filename="pacientes.csv"')
        self.assertIn('no-store', response['Cache-Control'])
        rows = list(csv.DictReader(StringIO(response.content.decode('utf-8-sig'))))
        self.assertEqual([row['Nombre'] for row in rows], ['Beatriz', 'Ángela'])
        self.assertEqual(rows[0]['País de nacimiento'], '')
        self.assertEqual(rows[0]['Observaciones'], "'=1+1")
        self.assertEqual(rows[1], {
            'Nº Historial': local_patient.n_historial,
            'Nombre': 'Ángela',
            'Apellido': 'Patient',
            'Fecha de nacimiento': '1990-05-10',
            'NIF': '123',
            'CIP': 'CIP-1',
            'Sexo': 'X',
            'Teléfono': '',
            'Código postal': '0',
            'Correo electrónico': 'test@example.test',
            'Domicilio': '',
            'Localidad': '',
            'Provincia': '',
            'Nacionalidad': 'Española',
            'País de nacimiento': 'España',
            'Etnia': 'Etnia de prueba',
            'Observaciones': 'Primera línea, con coma\nSegunda línea',
        })

    def test_csv_without_company_is_limited_to_patients_owned_by_the_user(self):
        user = User.objects.create_superuser('no-company-admin', 'admin@example.test', 'password')
        other_user = User.objects.create_user('no-company-user')
        self.patient(user, 'Propio', n_historial=None)
        self.patient(user, 'Propio', n_historial=None)
        self.patient(other_user, 'Ajeno')
        self.patient(None, 'Sin titular')
        url = reverse('patients2-export-csv')
        self.assertRedirects(self.client.get(url), reverse('auth_login'), fetch_redirect_response=False)

        self.client.force_login(user)
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        rows = list(csv.DictReader(StringIO(response.content.decode('utf-8-sig'))))
        self.assertEqual([row['Nombre'] for row in rows], ['Propio', 'Propio'])
