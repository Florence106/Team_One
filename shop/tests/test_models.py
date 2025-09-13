from django.test import TestCase
from django.utils import timezone
from shop.models import Product, User, Subscription
from datetime import timedelta

class ProductModelTest(TestCase):
    def test_create_product(self):
        p = Product.objects.create(name="Test Unit", slug="test-unit", price=1000.00)
        self.assertEqual(str(p), "Test Unit")
        self.assertTrue(p.stock >= 0)

class SubscriptionTest(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="tester", password="pass123", email="t@example.com")

    def test_subscription_creation(self):
        end = timezone.now() + timedelta(days=30)
        s = Subscription.objects.create(user=self.user, tier="basic", end_date=end, active=True)
        self.assertIn("basic", s.tier)
        self.assertTrue(s.active)

