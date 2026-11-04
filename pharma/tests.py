from django.test import TestCase
from django.contrib.auth.models import User
from django.urls import reverse


class OperationalHomeTests(TestCase):
    def test_index2_is_available_without_replacing_the_existing_home(self):
        user = User.objects.create_superuser('index2-admin', 'index2@example.test', 'password')
        self.client.force_login(user)

        response = self.client.get(reverse('pharma-index2'))

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'index2.html')
        self.assertEqual(reverse('pharma-index'), '/pharma/index/')
