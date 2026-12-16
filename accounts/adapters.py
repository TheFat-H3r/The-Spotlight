# accounts/adapters.py
from typing import cast

from allauth.account.adapter import DefaultAccountAdapter
from allauth.socialaccount.adapter import DefaultSocialAccountAdapter
from django.contrib import messages
from django.urls import reverse

from accounts.models import User
from .utils import redirect_by_role


class CustomAccountAdapter(DefaultAccountAdapter):
    def get_login_redirect_url(self, request):
        user = request.user
        if not isinstance(user, User):
            return reverse("accounts:login")

        # Guarantee Google users are always marked verified on login
        if user.auth_provider == User.AuthProvider.GOOGLE:
            if not user.is_email_verified:
                user.is_email_verified = True
                user.save(update_fields=["is_email_verified"])

            # Send incomplete Google profiles to onboarding
            if not user.full_name or not user.phone:
                messages.error(request, "Edit profile to start using the site.")
                return reverse("accounts:user_profile")

        return redirect_by_role(user).url


class CustomSocialAccountAdapter(DefaultSocialAccountAdapter):
    def pre_social_login(self, request, sociallogin):
        """Runs on EVERY Google login (including returning users & account linking)."""
        if sociallogin.account.provider != "google":
            return

        # If social account is already linked to an existing User
        if sociallogin.is_existing:
            user = cast(User, sociallogin.user)
            updated_fields = []
            if user.auth_provider != User.AuthProvider.GOOGLE:
                user.auth_provider = User.AuthProvider.GOOGLE
                updated_fields.append("auth_provider")
            if not user.google_id:
                user.google_id = sociallogin.account.uid
                updated_fields.append("google_id")
            if not user.is_email_verified:
                user.is_email_verified = True
                updated_fields.append("is_email_verified")
            if updated_fields:
                user.save(update_fields=updated_fields)
            return

        # If an unlinked User with the same email already exists, connect & verify them
        email = (getattr(sociallogin.user, "email", "") or "").strip().lower()
        if email:
            existing_user = User.objects.filter(email__iexact=email).first()
            if existing_user:
                sociallogin.connect(request, existing_user)
                existing_user.auth_provider = User.AuthProvider.GOOGLE
                existing_user.google_id = sociallogin.account.uid
                existing_user.is_email_verified = True
                existing_user.save(
                    update_fields=["auth_provider", "google_id", "is_email_verified"]
                )

    def save_user(self, request, sociallogin, form=None):
        """Runs when a brand-new user signs up via Google."""
        user = cast(User, super().save_user(request, sociallogin, form=form))
        if sociallogin.account.provider == "google":
            user.auth_provider = User.AuthProvider.GOOGLE
            user.google_id = sociallogin.account.uid
            user.is_email_verified = True
            user.role = User.Role.CUSTOMER
            user.save(
                update_fields=["auth_provider", "google_id", "is_email_verified", "role"]
            )
        return user