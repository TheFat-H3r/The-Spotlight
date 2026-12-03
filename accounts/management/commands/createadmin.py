import os

from django.core.management.base import BaseCommand
from django.contrib.auth import get_user_model


class Command(BaseCommand):
    help = "Create initial superuser"

    def handle(self, *args, **kwargs):
        User = get_user_model()

        email = os.environ.get("DJANGO_SUPERUSER_EMAIL")
        full_name = os.environ.get("DJANGO_SUPERUSER_FULL_NAME")
        password = os.environ.get("DJANGO_SUPERUSER_PASSWORD")

        if not all([email, full_name, password]):
            self.stdout.write(
                "Admin credentials not configured. Skipping."
            )
            return

        if User.objects.filter(email=email).exists():
            self.stdout.write("Admin already exists.")
            return

        User.objects.create_superuser( # type: ignore
            email=email,
            full_name=full_name,
            password=password,
        )

        self.stdout.write(
            self.style.SUCCESS("Superuser created successfully!")
        )