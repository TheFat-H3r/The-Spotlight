import re

from django.contrib import messages
from django.contrib.auth import logout, authenticate, login, update_session_auth_hash
from django.contrib.auth.decorators import login_required
from django.contrib.auth.forms import PasswordChangeForm
from django.db import IntegrityError, transaction
from django.forms import ValidationError
from django.shortcuts import redirect, render
from django.contrib.auth.mixins import LoginRequiredMixin
from django.urls import reverse
from django.views import View

from accounts.models import User, UserPreference
from accounts.utils import redirect_by_role, send_password_reset_email, send_verification_email
from stores.models import BusinessType, Category, Store

RWANDA_PROVINCES = {
    "Kigali",
    "Eastern Province",
    "Northern Province",
    "Southern Province",
    "Western Province",
}

class RegisterView(View):
    template_name = 'accounts/register.html'

    def get(self, request):
        if request.user.is_authenticated:
            if request.user.is_email_verified:
                return redirect('core:home')
            return redirect('accounts:resend_verification')
        return render(request, self.template_name)

    def post(self, request):
        full_name = request.POST.get('full_name', '').strip()
        email = request.POST.get('email', '').strip()
        phone = request.POST.get('phone', '').strip()
        role = request.POST.get('role', User.Role.CUSTOMER).strip()
        country = request.POST.get('country', User.Country.MAURITIUS).strip()
        user_category = request.POST.get('user_category', User.UserCategory.ALCHE_MU).strip()
        residence = request.POST.get('residence', '').strip()
        room_number = request.POST.get('room_number', '').strip().upper()
        street_address = request.POST.get('street_address', '').strip()
        city = request.POST.get('city', '').strip()
        postal_code = request.POST.get('postal_code', '').strip().upper()
        password = request.POST.get('password', '')
        confirm_password = request.POST.get('confirm_password', '')
        agree_terms = request.POST.get('agree_terms')

        context = {
            'full_name': full_name,
            'email': email,
            'phone': phone,
            'role': role,
            'country': country,
            'user_category': user_category,
            'residence': residence,
            'room_number': room_number,
            'street_address': street_address,
            'city': city,
            'postal_code': postal_code,
            'agree_terms': bool(agree_terms),
        }

        if not all([full_name, email, phone, country, user_category, password, confirm_password]):
            messages.error(request, "All required fields must be filled in.")
            return render(request, self.template_name, context)

        if not agree_terms:
            messages.error(request, "You must agree to the Terms & Conditions and Privacy Policy.")
            return render(request, self.template_name, context)

        if role == User.Role.ADMIN or role not in [User.Role.CUSTOMER, User.Role.VENDOR]:
            messages.error(request, "Administrator registration is restricted.")
            return render(request, self.template_name, context)

        if len(password) < 8:
            messages.error(request, "Password must be at least 8 characters long.")
            return render(request, self.template_name, context)

        if (
            not any(char.isdigit() for char in password)
            or not any(char.isalpha() for char in password)
            or not any(char in "!@#$%^&*()-_=+[]{}|;:'\",.<>?/`~" for char in password)
        ):
            messages.error(request, "Password must include a number, letter & symbol.")
            return render(request, self.template_name, context)

        if password != confirm_password:
            messages.error(request, "Passwords do not match.")
            return render(request, self.template_name, context)

        if User.objects.filter(email__iexact=email).exists():
            messages.error(request, "An account with this email address already exists.")
            return render(request, self.template_name, context)

        user = User(
            full_name=full_name,
            email=email.lower(),
            phone=phone,
            role=role,
            country=country,
            user_category=user_category,
            residence=residence,
            room_number=room_number,
            street_address=street_address,
            city=city,
            postal_code=postal_code,
            auth_provider=User.AuthProvider.EMAIL,  # type: ignore
            is_email_verified=False,
        )
        user.set_password(password)

        try:
            user.full_clean()
        except ValidationError as exc:
            for field_errors in exc.message_dict.values():
                for err in field_errors:
                    messages.error(request, err)
            return render(request, self.template_name, context)

        user.save()

        # Send Email Verification Link via Brevo API
        if user.auth_provider == User.AuthProvider.EMAIL:
            token = user.generate_email_verification_token()
            verification_path = reverse('accounts:verify_email_confirm', kwargs={'token': token})
            verification_url = request.build_absolute_uri(verification_path)

            send_verification_email(
                user_email=user.email,
                user_name=user.full_name,
                verification_url=verification_url
            )

            request.session['unverified_email'] = user.email

            # Redirect VENDOR straight to the vendor application form after signup
            if user.role == User.Role.VENDOR:
                request.session['pending_vendor_id'] = user.pk
                messages.success(
                    request,
                    "Account created! Please complete your vendor application below. Don't forget to verify your email via the link sent to your inbox."
                )
                return redirect('core:store-create')

            messages.success(request, "Registration successful! Check your email to activate your account.")
            return redirect('accounts:resend_verification')

        return redirect('core:home')
    

class VerifyEmailNoticeView(View):
    """Displays the static 'Check Your Inbox' card after registration or redirection."""
    template_name = 'accounts/verify_email.html'

    def get(self, request):
        if request.user.is_authenticated and request.user.is_email_verified:
            return redirect('core:home')

        # Obtain email from logged in user or temporary session key
        email = request.user.email if request.user.is_authenticated else request.session.get('unverified_email', '')
        return render(request, self.template_name, {'email': email})


class VerifyEmailConfirmView(View):
    """Handles verification token clicks from email."""
    def get(self, request, token):
        user = User.verify_email_token(token, max_age=600)  # type: ignore

        if user is None:
            messages.error(request, "The verification link is invalid or has expired.")
            return redirect('accounts:resend_verification')

        if not getattr(user, 'is_email_verified', False):
            user.is_email_verified = True
            user.save(update_fields=['is_email_verified'])
            messages.success(request, "Your email has been verified! You can now sign in.")
        else:
            messages.info(request, "Your email is already verified.")

        request.session.pop('unverified_email', None)
        return redirect('accounts:login')


class ResendVerificationEmailView(View):
    
    template_name = 'accounts/resend_verification.html'

    def get(self, request):
        if request.user.is_authenticated and request.user.is_email_verified:
            return redirect('core:home')

        email = request.user.email if request.user.is_authenticated else request.session.get('unverified_email', '')
        return render(request, self.template_name, {'email': email})

    def post(self, request):
        email = (request.POST.get('email') or '').strip().lower()
        context = {'email': email}

        if not email:
            messages.error(request, "Please enter your email address.")
            return render(request, self.template_name, context)

        user = User.objects.filter(email__iexact=email).first()
        success_message = "If an account associated with this email exists and requires verification, a new link has been sent."

        if user is None:
            messages.success(request, success_message)
            return redirect('accounts:login')

        is_email_provider = getattr(user, 'auth_provider', None) == getattr(User, 'AuthProvider', None).EMAIL  # type: ignore
        is_unverified = not getattr(user, 'is_email_verified', False)

        if is_email_provider and is_unverified:
            token = user.generate_email_verification_token()  # type: ignore
            verification_path = reverse('accounts:verify_email_confirm', kwargs={'token': token})
            verification_url = request.build_absolute_uri(verification_path)

            send_verification_email(
                user_email=user.email,
                user_name=getattr(user, 'full_name', user.email),
                verification_url=verification_url
            )

        messages.success(request, success_message)
        return redirect('accounts:login')


class LoginView(View):
    template_name = 'accounts/login.html'

    def get(self, request):
        # auto verify email if user login with Google and email is verified by Google
        if request.user.is_authenticated and request.user.auth_provider == User.AuthProvider.GOOGLE:
            if not request.user.is_email_verified:
                request.user.is_email_verified = True
                request.user.save(update_fields=['is_email_verified'])
                
        if request.user.is_authenticated:
            if request.user.is_email_verified or getattr(request.user, 'auth_provider', None) != getattr(User, 'AuthProvider', None).EMAIL:  # type: ignore
                if request.user.role == "customer":
                    return redirect('core:home')
                elif request.user.role == "vendor":
                    return redirect('shopkeeper:home')
                elif request.user.role == "admin":
                    return redirect('operations:admin-home')
            return redirect('accounts:resend_verification')
        return render(request, self.template_name)

    def post(self, request):
        email = (request.POST.get('email') or request.POST.get('username') or '').strip()
        password = request.POST.get('password', '')

        context = {'email': email}

        if not email or not password:
            messages.error(request, "Please enter both email and password.")
            return render(request, self.template_name, context)

        user = authenticate(request, email=email.lower(), password=password)

        if user is None:
            messages.error(request, "Invalid email or password.")
            return render(request, self.template_name, context)

        if not user.is_active:
            messages.error(request, "This account has been deactivated.")
            return render(request, self.template_name, context)

        # Unverified Check -> Lock login and send user to resend form page
        if getattr(user, 'auth_provider', None) == getattr(User, 'AuthProvider', None).EMAIL:  # type: ignore
            if not getattr(user, 'is_email_verified', False):
                request.session['unverified_email'] = user.email # type: ignore
                messages.warning(request, "Your email is not verified yet. Please request a new link below.")
                return redirect('accounts:resend_verification')

        if not request.POST.get('remember_me'):
            request.session.set_expiry(0)

        login(request, user, backend='django.contrib.auth.backends.ModelBackend')
        next_url = request.GET.get('next')
        if next_url:
            return redirect(next_url)
        return redirect_by_role(user)


class ProfileView(LoginRequiredMixin, View):
    template_name = 'accounts/profile.html'
    login_url = 'accounts:login'

    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return self.handle_no_permission()

        user = request.user
        if not user.is_email_verified: # type: ignore
            request.session['unverified_email'] = user.email # type: ignore
            return redirect('accounts:resend_verification')

        if user.role == User.Role.VENDOR: # type: ignore
            return redirect('shopkeeper:home')
        if user.role == User.Role.ADMIN: # type: ignore
            return redirect('operations:admin-settings')
        if user.role != User.Role.CUSTOMER: # type: ignore
            return redirect('core:home')

        return super().dispatch(request, *args, **kwargs)

    def _get_context(self, request, active_tab='dashboard', password_form=None):
        user = request.user
        preferences, _ = UserPreference.objects.get_or_create(user=user)

        return {
            'user_obj': user,
            'preferences': preferences,
            'active_tab': active_tab,
            'country_choices': User.Country.choices,
            'category_choices': User.UserCategory.choices,
            'residence_choices': User.Residence.choices,
            'course_choices': User.Course.choices,
            'currency_choices': UserPreference.Currency.choices,
            'language_choices': UserPreference.Language.choices,
            'scope_choices': UserPreference.MarketplaceScope.choices,
            'password_form': password_form or PasswordChangeForm(user),
            'orders': getattr(user, 'orders', None).all() if hasattr(user, 'orders') else [], # type: ignore
            'bookings': getattr(user, 'bookings', None).all() if hasattr(user, 'bookings') else [], # type: ignore
            'reviews': getattr(user, 'reviews', None).all() if hasattr(user, 'reviews') else [], # type: ignore
            'tickets': getattr(user, 'support_tickets', None).all() if hasattr(user, 'support_tickets') else [], # type: ignore
        }

    def get(self, request):
        active_tab = request.GET.get('tab', 'dashboard')
        return render(request, self.template_name, self._get_context(request, active_tab=active_tab))

    def post(self, request):
        user = request.user
        action = request.POST.get('action', 'update_profile')

        if action == 'update_preferences':
            return self._handle_preferences_update(request, user)

        if action == 'change_password':
            return self._handle_password_change(request, user)

        return self._handle_profile_update(request, user)

    def _handle_profile_update(self, request, user):
        full_name = request.POST.get('full_name', '').strip()
        phone = request.POST.get('phone', '').strip()
        country = request.POST.get('country', user.country).strip()
        user_category = request.POST.get('user_category', user.user_category).strip()

        # Optional academic fields (students)
        student_id = request.POST.get('student_id', '').strip()
        course = request.POST.get('course', '').strip()
        cohort = request.POST.get('cohort', '').strip().upper()

        # Conditional location fields
        residence = request.POST.get('residence', '').strip()
        room_number = request.POST.get('room_number', '').strip().upper()
        street_address = request.POST.get('street_address', '').strip()
        city = request.POST.get('city', '').strip()
        postal_code = request.POST.get('postal_code', '').strip().upper()

        avatar = request.FILES.get('avatar')

        if not full_name:
            messages.error(request, "Full name is required.")
            return render(request, self.template_name, self._get_context(request, active_tab='profile'))

        if not phone:
            messages.error(request, "Phone number is required.")
            return render(request, self.template_name, self._get_context(request, active_tab='profile'))

        user.full_name = full_name
        user.phone = phone
        user.country = country
        user.user_category = user_category
        user.student_id = student_id
        user.course = course
        user.cohort = cohort
        user.residence = residence
        user.room_number = room_number
        user.street_address = street_address
        user.city = city
        user.postal_code = postal_code

        if avatar:
            user.avatar = avatar

        try:
            user.full_clean()
        except ValidationError as exc:
            for field_errors in exc.message_dict.values():
                for err in field_errors:
                    messages.error(request, err)
            return render(request, self.template_name, self._get_context(request, active_tab='profile'))

        user.save()
        messages.success(request, "Your profile has been updated successfully.")
        return redirect(f"{reverse('accounts:user_profile')}?tab=profile")

    def _handle_preferences_update(self, request, user):
        preferences, _ = UserPreference.objects.get_or_create(user=user)

        preferred_currency = request.POST.get('preferred_currency', preferences.preferred_currency).strip()
        preferred_language = request.POST.get('preferred_language', preferences.preferred_language).strip()
        marketplace_scope = request.POST.get('marketplace_scope', preferences.marketplace_scope).strip()

        if preferred_currency not in UserPreference.Currency.values:
            messages.error(request, "Please select a valid currency.")
            return render(request, self.template_name, self._get_context(request, active_tab='preferences'))

        if preferred_language not in UserPreference.Language.values:
            messages.error(request, "Please select a valid language.")
            return render(request, self.template_name, self._get_context(request, active_tab='preferences'))

        if marketplace_scope not in UserPreference.MarketplaceScope.values:
            messages.error(request, "Please select a valid marketplace visibility scope.")
            return render(request, self.template_name, self._get_context(request, active_tab='preferences'))

        preferences.preferred_currency = preferred_currency
        preferences.preferred_language = preferred_language
        preferences.marketplace_scope = marketplace_scope
        preferences.email_order_updates = bool(request.POST.get('email_order_updates'))
        preferences.email_booking_updates = bool(request.POST.get('email_booking_updates'))
        preferences.email_announcements = bool(request.POST.get('email_announcements'))
        preferences.whatsapp_order_alerts = bool(request.POST.get('whatsapp_order_alerts'))
        preferences.in_app_notifications = bool(request.POST.get('in_app_notifications'))
        preferences.show_phone_to_vendors = bool(request.POST.get('show_phone_to_vendors'))
        preferences.save()

        messages.success(request, "Your preferences have been updated.")
        return redirect(f"{reverse('accounts:user_profile')}?tab=preferences")

    def _handle_password_change(self, request, user):
        if not user.has_usable_password():
            messages.error(request, "Google-authenticated accounts cannot set a local password here.")
            return redirect(f"{reverse('accounts:user_profile')}?tab=password")

        password_form = PasswordChangeForm(user, request.POST)
        if password_form.is_valid():
            updated_user = password_form.save()
            update_session_auth_hash(request, updated_user)
            messages.success(request, "Your password has been updated.")
            return redirect(f"{reverse('accounts:user_profile')}?tab=password")

        for field_errors in password_form.errors.values():
            for err in field_errors:
                messages.error(request, err) # type: ignore
        return render(
            request,
            self.template_name,
            self._get_context(request, active_tab='password', password_form=password_form),
        )

class PasswordResetRequestView(View):
    
    template_name = 'accounts/password_reset.html'

    def get(self, request):
        if request.user.is_authenticated:
            return redirect('core:home')
        return render(request, self.template_name)

    def post(self, request):
        email = (request.POST.get('email') or '').strip().lower()
        context = {'email': email}

        if not email:
            messages.error(request, "Please enter your email address.")
            return render(request, self.template_name, context)

        # 1. Check if an account with this email exists
        user = User.objects.filter(email__iexact=email).first()

        if user is None:
            messages.error(request, "No account found with this email address.")
            return render(request, self.template_name, context)

        # 2. Check if the account is active
        if not user.is_active:
            messages.error(request, "This account has been deactivated.")
            return render(request, self.template_name, context)

        # 3. Check if the account uses Email/Password authentication (not Google OAuth)
        if getattr(user, 'auth_provider', None) != User.AuthProvider.EMAIL:
            messages.error(request, "This account uses Google Sign-In. Please sign in with Google instead.")
            return render(request, self.template_name, context)

        # 4. Generate token and dispatch email via Brevo
        token = user.generate_password_reset_token()
        reset_path = reverse('accounts:password_reset_confirm', kwargs={'token': token})
        reset_url = request.build_absolute_uri(reset_path)

        try:
            send_password_reset_email(
                user_email=user.email,
                user_name=getattr(user, 'full_name', user.email),
                reset_url=reset_url
            )
        except Exception as e:
            print(f"Failed to dispatch password reset email: {e}")
            messages.error(request, "Unable to send reset email right now. Please try again shortly.")
            return render(request, self.template_name, context)

        messages.success(request, "A password reset link has been sent to your email address.")
            
    
class PasswordResetConfirmView(View):
    """Handles setting the new password when user clicks the reset link."""
    template_name = 'accounts/password_reset_confirm.html'

    def get(self, request, token):
        user = User.verify_password_reset_token(token, max_age=900)  # 15 minutes
        if user is None:
            messages.error(request, "The password reset link is invalid or has expired.")
            return redirect('accounts:password_reset')

        return render(request, self.template_name, {'token': token})

    def post(self, request, token):
        user = User.verify_password_reset_token(token, max_age=900)
        if user is None:
            messages.error(request, "The password reset link is invalid or has expired.")
            return redirect('accounts:password_reset')

        password = request.POST.get('password', '')
        confirm_password = request.POST.get('confirm_password', '')
        context = {'token': token}

        if not password or not confirm_password:
            messages.error(request, "Both password fields are required.")
            return render(request, self.template_name, context)

        if len(password) < 8:
            messages.error(request, "Password must be at least 8 characters long.")
            return render(request, self.template_name, context)

        if (
            not any(char.isdigit() for char in password)
            or not any(char.isalpha() for char in password)
            or not any(char in "!@#$%^&*()-_=+[]{}|;:'\",.<>?/`~" for char in password)
        ):
            messages.error(request, "Password must include a number, letter & symbol.")
            return render(request, self.template_name, context)

        if password != confirm_password:
            messages.error(request, "Passwords do not match.")
            return render(request, self.template_name, context)

        user.set_password(password)
        user.save(update_fields=['password'])

        messages.success(request, "Your password has been reset! You can now sign in with your new password.")
        return redirect('accounts:login')

def logout_view(request):
    logout(request)
    return redirect("accounts:login")


@login_required
def become_vendor(request):
    business_types = BusinessType.objects.all()
    categories = Category.objects.all()

    context = {
        "business_types": business_types,
        "categories": categories,
        "rwanda_provinces": sorted(RWANDA_PROVINCES),
    }

    if request.method == "POST":
        contact_email = request.POST.get("contact_email", "").strip() or request.user.email
        contact_phone = request.POST.get("contact_phone", "").strip()
        whatsapp = request.POST.get("whatsapp", "").strip()
        name = request.POST.get("name", "").strip()
        tagline = request.POST.get("tagline", "").strip()
        description = request.POST.get("description", "").strip()
        business_type_id = request.POST.get("business_type", "").strip()
        category_ids = request.POST.getlist("categories")
        country = request.POST.get("country", "").strip()
        region = request.POST.get("region", "").strip()
        city = request.POST.get("city", "").strip()
        full_address = request.POST.get("full_address", "").strip()
        campus_location = request.POST.get("campus_location", "").strip()
        offers_delivery = request.POST.get("offers_delivery") == "on"
        agree_terms = request.POST.get("agree_terms")
        logo = request.FILES.get("logo")
        banner = request.FILES.get("banner")

        context["form_data"] = request.POST

        if not all([contact_email, contact_phone, name, business_type_id, country, agree_terms]):
            messages.error(request, "Please fill in all required fields and accept the terms and conditions.")
            return render(request, "accounts/become-vendor.html", context)

        if country not in Store.Country.values:
            messages.error(request, "Please select a valid country.")
            return render(request, "accounts/become-vendor.html", context)

        if country == Store.Country.RWANDA:
            if not all([region, city, full_address]):
                messages.error(request, "Please provide your province, city, and full street address in Rwanda.")
                return render(request, "accounts/become-vendor.html", context)
            if region not in RWANDA_PROVINCES:
                messages.error(request, "Please select a valid province in Rwanda.")
                return render(request, "accounts/become-vendor.html", context)
            pickup_location = full_address
        else:  # Store.Country.MAURITIUS
            if not campus_location:
                messages.error(request, "Please enter your campus location in Mauritius.")
                return render(request, "accounts/become-vendor.html", context)
            pickup_location = campus_location
            region = ""
            city = ""

        if Store.objects.filter(owner=request.user, name__iexact=name).exists():
            messages.error(request, f"You already have a store named '{name}'. Please choose another name.")
            return render(request, "accounts/become-vendor.html", context)

        business_type = BusinessType.objects.filter(pk=business_type_id).first()
        if not business_type:
            messages.error(request, "Please select a valid business type.")
            return render(request, "accounts/become-vendor.html", context)

        max_size = 5 * 1024 * 1024
        if (logo and logo.size > max_size) or (banner and banner.size > max_size):
            messages.error(request, "Logo and cover images must be 5MB or smaller.")
            return render(request, "accounts/become-vendor.html", context)

        try:
            with transaction.atomic():
                store = Store.objects.create(
                    owner=request.user,
                    name=name,
                    tagline=tagline,
                    description=description,
                    business_type=business_type,
                    contact_email=contact_email,
                    contact_phone=contact_phone,
                    whatsapp=whatsapp,
                    country=country,
                    region=region,
                    city=city,
                    pickup_location=pickup_location,
                    offers_delivery=offers_delivery,
                    logo=logo,
                    banner=banner,
                    status=Store.Status.DRAFT,
                )

                if category_ids:
                    valid_categories = Category.objects.filter(pk__in=category_ids)
                    store.categories.set(valid_categories)

                if getattr(request.user, "role", None) == "customer":
                    request.user.role = "vendor"
                    request.user.save(update_fields=["role"])

        except IntegrityError:
            messages.error(request, "Could not create your store due to a duplicate name. Please try again.")
            return render(request, "accounts/become-vendor.html", context)

        messages.success(
            request,
            f"Your store '{store.name}' has been created as a draft and submitted for review!",
        )
        return redirect("shopkeeper:home")

    return render(request, "accounts/become-vendor.html", context)

def google_onboard(request):
    user = request.user

    if not user.is_authenticated:
        return redirect('accounts:login')

    if user.auth_provider != User.AuthProvider.GOOGLE:
        return redirect('accounts:login')

    if not user.full_name or not user.country or not user.phone:
        return redirect_by_role(user, onboarding=True, request=request)

    return redirect_by_role(user, request=request)