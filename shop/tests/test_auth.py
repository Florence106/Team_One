import pytest
from django.contrib.auth import get_user_model
from django.urls import reverse
from rest_framework.test import APIClient

User = get_user_model()  

@pytest.mark.django_db
def test_user_can_signup_and_get_jwt():
    client = APIClient()
    response = client.post(reverse("signup"), {
        "username": "newuser",
        "email": "newuser@example.com",
        "password": "testpass123"
    })
    assert response.status_code == 201
    assert "access_token" in response.data  


@pytest.mark.django_db
def test_user_login_gets_jwt():
    User.objects.create_user(
        username="jwtuser", email="jwt@example.com", password="jwtpass123"
    )
    client = APIClient()
    response = client.post(reverse("login"), {
        "username": "jwtuser",
        "password": "jwtpass123"
    })
    assert response.status_code == 200
    assert "access_token" in response.data  # ✅ fixed key


@pytest.mark.django_db
def test_protected_view_requires_jwt():
    client = APIClient()
    response = client.get(reverse("protected_view"))
    
    # Debug output
    print(f"Response status: {response.status_code}")
    print(f"Response content: {response.content}")
    
    assert response.status_code == 401  # Should be unauthorized without JWT


@pytest.mark.django_db
def test_valid_jwt_allows_access():
    User.objects.create_user(
        username="jwtaccess", email="jwtaccess@example.com", password="jwt12345"
    )
    client = APIClient()
    login_response = client.post(reverse("login"), {
        "username": "jwtaccess",
        "password": "jwt12345"
    })
    token = login_response.data["access_token"]  # ✅ fixed key

    client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
    response = client.get(reverse("protected_view"))
    assert response.status_code == 200
