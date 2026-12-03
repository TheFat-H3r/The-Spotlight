from django.contrib.auth.models import (
    AbstractBaseUser,
    BaseUserManager,
    PermissionsMixin,
)
from cloudinary.models import CloudinaryField
from django.db import models
from django.conf import settings
from django.db.models.signals import post_save
from django.dispatch import receiver
from django.forms import ValidationError
from django.utils import timezone
from django.core.validators import RegexValidator
from django.core.signing import TimestampSigner, BadSignature, SignatureExpired



class UserManager(BaseUserManager):
    """Manager for a User model that logs in with email instead of username."""

    use_in_migrations = True

    def _create_user(self, email, password, **extra_fields):
        if not email:
            raise ValueError("An email address is required.")
        email = self.normalize_email(email).lower()
        user = self.model(email=email, **extra_fields)
        user.set_password(password)
        user.save(using=self._db)
        return user

    def create_user(self, email, password=None, **extra_fields):
        extra_fields.setdefault("is_staff", False)
        extra_fields.setdefault("is_superuser", False)
        extra_fields.setdefault("role", User.Role.CUSTOMER)
        return self._create_user(email, password, **extra_fields)

    def create_superuser(self, email, password=None, **extra_fields):
        extra_fields.setdefault("is_staff", True)
        extra_fields.setdefault("is_superuser", True)
        extra_fields.setdefault("is_email_verified", True)
        extra_fields.setdefault("role", User.Role.ADMIN)

        if extra_fields.get("is_staff") is not True:
            raise ValueError("Superuser must have is_staff=True.")
        if extra_fields.get("is_superuser") is not True:
            raise ValueError("Superuser must have is_superuser=True.")
        return self._create_user(email, password, **extra_fields)


class User(AbstractBaseUser, PermissionsMixin):
    """Spotlight user. One model, three roles: customer, vendor, admin."""

    class Role(models.TextChoices):
        CUSTOMER = "customer", "Customer"
        VENDOR = "vendor", "Vendor"
        ADMIN = "admin", "Administrator"

    class AuthProvider(models.TextChoices):
        EMAIL = "email", "Email & password"
        GOOGLE = "google", "Google"

    class Country(models.TextChoices):
        MAURITIUS = "MU", "Mauritius"
        RWANDA = "RW", "Rwanda"

    class UserCategory(models.TextChoices):
        ALCHE_MU = "ALCHE_MU", "ALCHE Student (Mauritius)"
        ALU_RW = "ALU_RW", "ALU Student (Rwanda)"
        OUTSIDER_MU = "OUTSIDER_MU", "Outsider (Mauritius)"
        OUTSIDER_RW = "OUTSIDER_RW", "Outsider (Rwanda)"

    class Residence(models.TextChoices):
        MAPS = "Maps", "Maps"
        SONGHAI = "Songhai", "Songhai"
        KONGO = "Kongo", "Kongo"
        AKSUM = "Aksum", "Aksum"

    class Course(models.TextChoices):
        CS = "CS", "CS"
        SE = "SE", "SE"
        EL = "EL", "EL"
        IBT = "IBT", "IBT"

    phone_validator = RegexValidator(
        regex=r"^\+?\d{7,15}$",
        message="Enter a valid phone number (7-15 digits, optional leading +).",
    )

    mauritius_postcode_validator = RegexValidator(
        regex=r"^(?:\d{5}|[AR]\d{4})$",
        message="Enter a valid 5-character Mauritius postal code (e.g., 21001).",
    )

    # Identity
    email = models.EmailField(unique=True)
    full_name = models.CharField(max_length=150)
    phone = models.CharField(
        max_length=16, blank=True, validators=[phone_validator]
    )
    avatar = CloudinaryField("image", folder="avatars", blank=True, null=True)

    # Campus info (optional; useful for trust and vendor verification)
    student_id = models.CharField(max_length=30, blank=True)

    # Sign-in method (Google users have no usable password)
    auth_provider = models.CharField(
        max_length=10, choices=AuthProvider.choices, default=AuthProvider.EMAIL
    )
    google_id = models.CharField(
        max_length=64, unique=True, null=True, blank=True
    )

    # Access control
    role = models.CharField(
        max_length=10, choices=Role.choices, default=Role.CUSTOMER, db_index=True
    )

    # Country & User Segment
    country = models.CharField(
        max_length=2,
        choices=Country.choices,
        default=Country.MAURITIUS,
        db_index=True,
    )
    user_category = models.CharField(
        max_length=20,
        choices=UserCategory.choices,
        default=UserCategory.ALCHE_MU,
        db_index=True,
    )

    # Academic info (for ALCHE Mauritius & ALU Rwanda students)
    course = models.CharField(
        max_length=4,
        choices=Course.choices,
        blank=True,
        help_text="Your course of study.",
    )
    cohort = models.CharField(
        max_length=4,
        blank=True,
        validators=[
            RegexValidator(
                regex=r"^[A-Z]'\d{2}$",
                message="Cohort must strictly match the format F'25 (uppercase letter, apostrophe, and 2 digits).",
            )
        ],
        help_text="Format: F'25",
    )

    # Locating: ALCHE Mauritius students only
    residence = models.CharField(
        max_length=20,
        choices=Residence.choices,
        blank=True,
        help_text="Campus residence hall (ALCHE Mauritius students only).",
    )
    room_number = models.CharField(
        max_length=4,
        blank=True,
        validators=[
            RegexValidator(
                regex=r"^[A-Z]\d{3}$",
                message="Room number must strictly match the format S101 (1 uppercase letter followed by 3 digits).",
            )
        ],
        help_text="Format: S101",
    )

    # Locating: ALU Rwanda students + Outsiders (both countries)
    street_address = models.CharField(
        max_length=255,
        blank=True,
        help_text="Campus/Kigali address for ALU Rwanda, or full street address for outsiders.",
    )
    city = models.CharField(
        max_length=100,
        blank=True,
        help_text="Town / City / District (for outsiders in Mauritius and Rwanda).",
    )
    postal_code = models.CharField(
        max_length=10,
        blank=True,
        validators=[mauritius_postcode_validator],
        help_text="Postal code (required for outsiders in Mauritius).",
    )

    # Status flags
    is_active = models.BooleanField(default=True)
    is_staff = models.BooleanField(default=False)  # Django admin site access
    is_email_verified = models.BooleanField(default=False)

    # Timestamps
    date_joined = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)

    objects = UserManager()

    USERNAME_FIELD = "email"
    REQUIRED_FIELDS = ["full_name"]

    class Meta:  # type: ignore
        ordering = ["-date_joined"]

    def __str__(self):
        return self.email

    def get_full_name(self):
        return self.full_name

    def get_short_name(self):
        return self.full_name.split(" ")[0] if self.full_name else self.email

    # Convenience role checks (use these in permission classes)
    @property
    def is_customer(self):
        return self.role == self.Role.CUSTOMER

    @property
    def is_vendor(self):
        return self.role == self.Role.VENDOR

    @property
    def is_platform_admin(self):
        return self.role == self.Role.ADMIN

    @property
    def is_student(self):
        return self.user_category in (
            self.UserCategory.ALCHE_MU,
            self.UserCategory.ALU_RW,
        )

    @property
    def formatted_location(self):
        if self.user_category == self.UserCategory.ALCHE_MU:
            if self.residence and self.room_number:
                return f"{self.residence} — Room {self.room_number}"
            return self.residence or "Not set"
        if self.user_category == self.UserCategory.ALU_RW:
            return self.street_address or "Not set"
        if self.user_category == self.UserCategory.OUTSIDER_MU:
            parts = [self.street_address, self.city, self.postal_code]
            return ", ".join(p for p in parts if p) or "Not set"
        parts = [self.street_address, self.city]
        return ", ".join(p for p in parts if p) or "Not set"

    def clean(self):
        super().clean()
        if self.auth_provider == self.AuthProvider.GOOGLE:
            self.is_email_verified = True

        errors = {}

        # 1. Enforce Country <-> Category consistency
        if self.user_category in (
            self.UserCategory.ALCHE_MU,
            self.UserCategory.OUTSIDER_MU,
        ):
            if self.country != self.Country.MAURITIUS:
                errors["country"] = "Selected user category requires Mauritius."
        elif self.user_category in (
            self.UserCategory.ALU_RW,
            self.UserCategory.OUTSIDER_RW,
        ):
            if self.country != self.Country.RWANDA:
                errors["country"] = "Selected user category requires Rwanda."

        # 2. ALCHE Mauritius Students -> Residence + Room Number only
        if self.user_category == self.UserCategory.ALCHE_MU:
            if not self.residence:
                errors["residence"] = "Residence hall is required for ALCHE Mauritius students."
            if not self.room_number:
                errors["room_number"] = "Room number is required for ALCHE Mauritius students."
            self.street_address = ""
            self.city = ""
            self.postal_code = ""

        # 3. ALU Rwanda Students -> Address required (no residence or postal code)
        elif self.user_category == self.UserCategory.ALU_RW:
            if not self.street_address:
                errors["street_address"] = "Address is required for ALU Rwanda students."
            self.residence = ""
            self.room_number = ""
            self.postal_code = ""

        # 4. Outsiders Mauritius -> Full Address (Street + City) + Postal Code
        elif self.user_category == self.UserCategory.OUTSIDER_MU:
            if not self.street_address:
                errors["street_address"] = "Full street address is required."
            if not self.city:
                errors["city"] = "Town or city is required."
            if not self.postal_code:
                errors["postal_code"] = "Postal code is required for outsiders in Mauritius."
            self.residence = ""
            self.room_number = ""
            self.student_id = ""
            self.course = ""
            self.cohort = ""

        # 5. Outsiders Rwanda -> Full Address (Street/Sector + City), no postal code
        elif self.user_category == self.UserCategory.OUTSIDER_RW:
            if not self.street_address:
                errors["street_address"] = "Full street/sector address is required."
            if not self.city:
                errors["city"] = "City/district is required."
            self.residence = ""
            self.room_number = ""
            self.postal_code = ""
            self.student_id = ""
            self.course = ""
            self.cohort = ""

        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        if self.auth_provider == self.AuthProvider.GOOGLE:
            self.is_email_verified = True
            update_fields = kwargs.get("update_fields")
            if update_fields is not None and "auth_provider" in update_fields:
                kwargs["update_fields"] = set(update_fields) | {"is_email_verified"}

        super().save(*args, **kwargs)

    def generate_email_verification_token(self) -> str:
        """Generates a cryptographically signed token containing user's PK."""
        signer = TimestampSigner()
        return signer.sign(self.pk)

    @staticmethod
    def verify_email_token(token: str, max_age: int = 600):
        """
        Verifies token within max_age (default: 600s / 10 minutes).
        Returns User instance if valid, None if invalid or expired.
        """
        signer = TimestampSigner()
        try:
            user_id = signer.unsign(token, max_age=max_age)
            return User.objects.get(pk=user_id)
        except (BadSignature, SignatureExpired, User.DoesNotExist):
            return None

    def generate_password_reset_token(self) -> str:
        """Generates a signed token containing user PK and a password hash fragment."""
        signer = TimestampSigner(salt="password-reset")
        payload = f"{self.pk}:{self.password[-10:]}"
        return signer.sign(payload)

    @staticmethod
    def verify_password_reset_token(token: str, max_age: int = 600):
        """
        Verifies password reset token within max_age (default: 600s / 10 minutes).
        Returns User instance if valid and password hasn't changed since issuance.
        """
        signer = TimestampSigner(salt="password-reset")
        try:
            unsigned_data = signer.unsign(token, max_age=max_age)
            user_id, pwd_fragment = unsigned_data.split(":", 1)
            user = User.objects.get(pk=user_id)
            if user.password[-10:] == pwd_fragment:
                return user
            return None
        except (BadSignature, SignatureExpired, ValueError, User.DoesNotExist):
            return None


class UserPreference(models.Model):
    class Currency(models.TextChoices):
        MUR = "MUR", "Mauritian Rupee (MUR)"
        RWF = "RWF", "Rwandan Franc (RWF)"
        USD = "USD", "US Dollar (USD)"

    class Language(models.TextChoices):
        EN = "en", "English"
        FR = "fr", "Français"
        RW = "rw", "Kinyarwanda"

    class MarketplaceScope(models.TextChoices):
        MY_COUNTRY = "MY_COUNTRY", "My Country / Campus Only"
        ALL = "ALL", "All Campuses & Regions"

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="preferences",
    )
    preferred_currency = models.CharField(
        max_length=3,
        choices=Currency.choices,
        default=Currency.MUR,
    )
    preferred_language = models.CharField(
        max_length=5,
        choices=Language.choices,
        default=Language.EN,
    )
    marketplace_scope = models.CharField(
        max_length=15,
        choices=MarketplaceScope.choices,
        default=MarketplaceScope.MY_COUNTRY,
    )

    # Notification preferences
    email_order_updates = models.BooleanField(default=True)
    email_booking_updates = models.BooleanField(default=True)
    email_announcements = models.BooleanField(default=True)
    whatsapp_order_alerts = models.BooleanField(default=False)
    in_app_notifications = models.BooleanField(default=True)

    # Privacy & communication
    show_phone_to_vendors = models.BooleanField(default=True)

    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"Preferences for {self.user.email}"


@receiver(post_save, sender=User)
def create_default_user_preferences(sender, instance, created, **kwargs):
    if created:
        default_currency = (
            UserPreference.Currency.RWF
            if instance.country == User.Country.RWANDA
            else UserPreference.Currency.MUR
        )
        UserPreference.objects.get_or_create(
            user=instance,
            defaults={"preferred_currency": default_currency},
        )