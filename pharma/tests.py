from django.test import TestCase
from django.contrib.auth.models import User
from django.urls import reverse
from django.test.client import RequestFactory

from account.models import Company
from pharma.models import Pacientes, PatientShared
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

    def patient(self, owner, name):
        return Pacientes.objects.create(
            id_user=owner, n_orden='1', nombre=name, apellido='Patient', sexo='X',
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
