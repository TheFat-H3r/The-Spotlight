from datetime import datetime, timedelta

from django import forms
from django.utils import timezone
from django.utils.text import slugify
from marketing.models import Advertisement, Announcement
from operations.models import Complaint
from stores.models import BusinessType, Category, Product, Review, Service, Store
from transactions.models import AvailabilitySlot, Booking, Order


DAYS_OF_WEEK = [
    ("mon", "Monday"),
    ("tue", "Tuesday"),
    ("wed", "Wednesday"),
    ("thu", "Thursday"),
    ("fri", "Friday"),
    ("sat", "Saturday"),
    ("sun", "Sunday"),
]
RWANDA_PROVINCE_CHOICES = [
    ("", "Select a province..."),
    ("Kigali", "Kigali"),
    ("Eastern Province", "Eastern Province"),
    ("Northern Province", "Northern Province"),
    ("Southern Province", "Southern Province"),
    ("Western Province", "Western Province"),
]


class StoreProfileForm(forms.ModelForm):
    """Used for creating a vendor's single store or editing its public identity."""

    categories = forms.ModelMultipleChoiceField(
        queryset=Category.objects.all(),
        required=False,
        widget=forms.CheckboxSelectMultiple(attrs={"class": "form-check-input"}),
    )

    # Rwanda-specific location inputs
    rwanda_region = forms.ChoiceField(
        choices=RWANDA_PROVINCE_CHOICES,
        required=False,
        label="Province",
        widget=forms.Select(attrs={"class": "form-select", "id": "id_rwanda_region"}),
    )
    rwanda_city = forms.CharField(
        max_length=100,
        required=False,
        label="City / District",
        widget=forms.TextInput(
            attrs={
                "class": "form-control",
                "id": "id_rwanda_city",
                "placeholder": "e.g. Kigali, Gasabo, Huye",
            }
        ),
    )
    rwanda_address = forms.CharField(
        max_length=255,
        required=False,
        label="Full Street / Building Address",
        widget=forms.TextInput(
            attrs={
                "class": "form-control",
                "id": "id_rwanda_address",
                "placeholder": "e.g. KG 7 Ave, Kigali Heights, 2nd Floor",
            }
        ),
    )

    # Mauritius-specific campus CharField
    mauritius_campus = forms.CharField(
        max_length=255,
        required=False,
        label="Campus Location",
        widget=forms.TextInput(
            attrs={
                "class": "form-control",
                "id": "id_mauritius_campus",
                "placeholder": "e.g. Kongo K212, Songhai Kitchen 2 or Maps M110",
            }
        ),
    )

    class Meta:
        model = Store
        fields = [
            "name",
            "business_type",
            "tagline",
            "description",
            "logo",
            "banner",
            "categories",
            "contact_phone",
            "contact_email",
            "whatsapp",
            "country",
            "offers_delivery",
        ]
        widgets = {
            "name": forms.TextInput(
                attrs={"class": "form-control", "placeholder": "e.g. Nova Tech Studio"}
            ),
            "business_type": forms.Select(attrs={"class": "form-select"}),
            "tagline": forms.TextInput(
                attrs={
                    "class": "form-control",
                    "placeholder": "Short catchy summary (max 160 chars)",
                }
            ),
            "description": forms.Textarea(
                attrs={
                    "class": "form-control",
                    "rows": 4,
                    "placeholder": "Tell customers about your business...",
                }
            ),
            "logo": forms.ClearableFileInput(
                attrs={"class": "form-control", "accept": "image/*"}
            ),
            "banner": forms.ClearableFileInput(
                attrs={"class": "form-control", "accept": "image/*"}
            ),
            "contact_phone": forms.TextInput(
                attrs={"class": "form-control", "placeholder": "+250 7XX XXX XXX"}
            ),
            "contact_email": forms.EmailInput(
                attrs={"class": "form-control", "placeholder": "store@example.com"}
            ),
            "whatsapp": forms.TextInput(
                attrs={"class": "form-control", "placeholder": "+250 7XX XXX XXX"}
            ),
            "country": forms.Select(
                attrs={"class": "form-select", "id": "id_country"}
            ),
            "offers_delivery": forms.CheckboxInput(attrs={"class": "form-check-input"}),
        }

    def __init__(self, *args, **kwargs):
        self.owner = kwargs.pop("owner", None)
        super().__init__(*args, **kwargs)
        self.fields["business_type"].queryset = BusinessType.objects.all()  # type: ignore

        # Lock business_type once the store already exists so existing orders/bookings don't mismatch
        if self.instance and self.instance.pk:
            self.fields["business_type"].disabled = True
            self.fields["business_type"].help_text = (
                "Business type is locked after creation. Contact support via Business Verification to request a change."
            )

            # Pre-populate location fields from existing Store instance
            if self.instance.country == Store.Country.MAURITIUS:
                self.initial["mauritius_campus"] = self.instance.pickup_location
            else:
                self.initial["rwanda_region"] = self.instance.region
                self.initial["rwanda_city"] = self.instance.city
                self.initial["rwanda_address"] = self.instance.pickup_location

    def clean_name(self):
        name = self.cleaned_data["name"].strip()
        qs = Store.objects.filter(owner=self.owner, name__iexact=name)
        if self.instance and self.instance.pk:
            qs = qs.exclude(pk=self.instance.pk)
        if qs.exists():
            raise forms.ValidationError("You already have a store with this name.")
        return name

    def clean(self):
        cleaned_data = super().clean()
        assert cleaned_data is not None
        country = cleaned_data.get("country")

        if country == Store.Country.RWANDA:
            region = cleaned_data.get("rwanda_region", "").strip()
            city = cleaned_data.get("rwanda_city", "").strip()
            address = cleaned_data.get("rwanda_address", "").strip()

            if not region:
                self.add_error("rwanda_region", "Please select a province in Rwanda.")
            if not city:
                self.add_error("rwanda_city", "Please enter a city or district.")
            if not address:
                self.add_error(
                    "rwanda_address", "Please provide your full street or building address."
                )

            cleaned_data["resolved_region"] = region
            cleaned_data["resolved_city"] = city
            cleaned_data["resolved_pickup"] = address

        elif country == Store.Country.MAURITIUS:
            campus_location = cleaned_data.get("mauritius_campus", "").strip()
            if not campus_location:
                self.add_error(
                    "mauritius_campus", "Please enter your campus location in Mauritius."
                )

            cleaned_data["resolved_region"] = ""
            cleaned_data["resolved_city"] = ""
            cleaned_data["resolved_pickup"] = campus_location

        return cleaned_data

    def _post_clean(self):
        # Assign resolved location fields onto self.instance BEFORE ModelForm runs model.full_clean()
        self.instance.region = self.cleaned_data.get("resolved_region", "")
        self.instance.city = self.cleaned_data.get("resolved_city", "")
        self.instance.pickup_location = self.cleaned_data.get("resolved_pickup", "")
        super()._post_clean() # type: ignore

    def save(self, commit=True):
        store = super().save(commit=False)
        store.region = self.cleaned_data.get("resolved_region", "")
        store.city = self.cleaned_data.get("resolved_city", "")
        store.pickup_location = self.cleaned_data.get("resolved_pickup", "")
        if commit:
            store.save()
            self.save_m2m()
        return store


class StoreSettingsForm(forms.ModelForm):
    """
    Operational settings: social links, structured opening hours, fulfillment (products),
    or appointment location & booking availability (services).
    """

    instagram = forms.URLField(
        required=False,
        widget=forms.URLInput(
            attrs={"class": "form-control", "placeholder": "https://instagram.com/yourhandle"}
        ),
    )
    facebook = forms.URLField(
        required=False,
        widget=forms.URLInput(
            attrs={"class": "form-control", "placeholder": "https://facebook.com/yourpage"}
        ),
    )
    tiktok = forms.URLField(
        required=False,
        widget=forms.URLInput(
            attrs={"class": "form-control", "placeholder": "https://tiktok.com/@yourhandle"}
        ),
    )
    website = forms.URLField(
        required=False,
        widget=forms.URLInput(
            attrs={"class": "form-control", "placeholder": "https://yourwebsite.com"}
        ),
    )

    class Meta:
        model = Store
        fields = [
            "pickup_location",
            "offers_delivery",
            "is_accepting_orders",
        ]
        widgets = {
            "pickup_location": forms.TextInput(
                attrs={
                    "class": "form-control",
                    "placeholder": "e.g. ALCHE Campus — Student Hub / Room S101",
                }
            ),
            "offers_delivery": forms.CheckboxInput(attrs={"class": "form-check-input"}),
            "is_accepting_orders": forms.CheckboxInput(attrs={"class": "form-check-input"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        social = (self.instance.social_links or {}) if self.instance else {}
        self.fields["instagram"].initial = social.get("instagram", "")
        self.fields["facebook"].initial = social.get("facebook", "")
        self.fields["tiktok"].initial = social.get("tiktok", "")
        self.fields["website"].initial = social.get("website", "")

        # Tailor labels/visibility to store type
        if self.instance and self.instance.pk:
            if self.instance.accepts_bookings and not self.instance.accepts_orders:
                self.fields["pickup_location"].label = "Service / Appointment Location"
                self.fields["pickup_location"].help_text = (
                    "Where clients meet you or receive the service."
                )
                self.fields["is_accepting_orders"].label = "Accepting New Bookings"
                self.fields["is_accepting_orders"].help_text = (
                    "Switch off to pause new appointment requests during breaks."
                )
                self.fields.pop("offers_delivery", None)
            elif self.instance.accepts_bookings and self.instance.accepts_orders:
                self.fields["pickup_location"].label = "Pickup & Service Location"
                self.fields["is_accepting_orders"].label = "Accepting New Orders & Bookings"

    def save(self, commit=True):
        store = super().save(commit=False)
        store.social_links = {
            key: val.strip()
            for key, val in {
                "instagram": self.cleaned_data.get("instagram", ""),
                "facebook": self.cleaned_data.get("facebook", ""),
                "tiktok": self.cleaned_data.get("tiktok", ""),
                "website": self.cleaned_data.get("website", ""),
            }.items()
            if val and val.strip()
        }
        if commit:
            store.save()
        return store


class VerificationComplaintForm(forms.Form):
    """Allows a vendor to submit a verification appeal or status inquiry to admins."""

    SUBJECT_CHOICES = [
        ("verification_review", "Request Verification / Activation Review"),
        ("suspension_appeal", "Appeal Store Suspension"),
        ("business_type_change", "Request Business Type Change"),
        ("other", "Other Moderation Inquiry"),
    ]

    subject = forms.ChoiceField(
        choices=SUBJECT_CHOICES,
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    message = forms.CharField(
        min_length=15,
        widget=forms.Textarea(
            attrs={
                "class": "form-control",
                "rows": 4,
                "placeholder": "Explain your request or provide details for the admin team...",
            }
        ),
    )

class ProductForm(forms.ModelForm):
    class Meta:
        model = Product
        fields = [
            "name",
            "category",
            "price",
            "stock",
            "image",
            "description",
            "is_available",
            "is_featured",
        ]
        widgets = {
            "name": forms.TextInput(
                attrs={"class": "form-control", "placeholder": "e.g. Custom ALCHE Hoodie"}
            ),
            "category": forms.Select(attrs={"class": "form-select"}),
            "price": forms.NumberInput(
                attrs={"class": "form-control", "step": "0.01", "min": "0", "placeholder": "0.00"}
            ),
            "stock": forms.NumberInput(
                attrs={"class": "form-control", "min": "0", "placeholder": "0"}
            ),
            "image": forms.ClearableFileInput(
                attrs={"class": "form-control", "accept": "image/*"}
            ),
            "description": forms.Textarea(
                attrs={
                    "class": "form-control",
                    "rows": 3,
                    "placeholder": "Describe materials, sizes, colors, or usage details...",
                }
            ),
            "is_available": forms.CheckboxInput(attrs={"class": "form-check-input"}),
            "is_featured": forms.CheckboxInput(attrs={"class": "form-check-input"}),
        }

    def __init__(self, *args, **kwargs):
        self.store = kwargs.pop("store", None)
        super().__init__(*args, **kwargs)

        # Scope category choices to the store's selected categories if configured, otherwise all categories
        if self.store and self.store.categories.exists():
            self.fields["category"].queryset = self.store.categories.all() # type: ignore
        else:
            self.fields["category"].queryset = Category.objects.all() # type: ignore
        self.fields["category"].empty_label = "— Uncategorized —" # type: ignore

    def clean_price(self):
        price = self.cleaned_data.get("price")
        if price is None:
            return 0
        if price < 0:
            raise forms.ValidationError("Price cannot be negative.")
        return price

    def save(self, commit=True):
        product = super().save(commit=False)
        if self.store:
            product.store = self.store

        # Generate a unique slug from name if creating or if slug is empty
        if not product.slug:
            base_slug = slugify(product.name)[:240] or "product"
            slug = base_slug
            counter = 2
            qs = Product.objects.all()
            if product.pk:
                qs = qs.exclude(pk=product.pk)
            while qs.filter(slug=slug).exists():
                slug = f"{base_slug}-{counter}"
                counter += 1
            product.slug = slug

        if commit:
            product.save()
        return product


class ServiceForm(forms.ModelForm):
    class Meta:
        model = Service
        fields = [
            "name",
            "category",
            "starting_price",
            "image",
            "description",
            "is_available",
            "is_featured",
        ]
        widgets = {
            "name": forms.TextInput(
                attrs={"class": "form-control", "placeholder": "e.g. Box Braids / 1-on-1 Python Tutoring"}
            ),
            "category": forms.Select(attrs={"class": "form-select"}),
            "starting_price": forms.NumberInput(
                attrs={"class": "form-control", "step": "0.01", "min": "0", "placeholder": "0.00"}
            ),
            "image": forms.ClearableFileInput(
                attrs={"class": "form-control", "accept": "image/*"}
            ),
            "description": forms.Textarea(
                attrs={
                    "class": "form-control",
                    "rows": 3,
                    "placeholder": "Describe what's included, duration, preparation tips, etc...",
                }
            ),
            "is_available": forms.CheckboxInput(attrs={"class": "form-check-input"}),
            "is_featured": forms.CheckboxInput(attrs={"class": "form-check-input"}),
        }

    def __init__(self, *args, **kwargs):
        self.store = kwargs.pop("store", None)
        super().__init__(*args, **kwargs)

        if self.store and self.store.categories.exists():
            self.fields["category"].queryset = self.store.categories.all() # type: ignore
        else:
            self.fields["category"].queryset = Category.objects.all() # type: ignore
        self.fields["category"].empty_label = "— Uncategorized —" # type: ignore

    def clean_starting_price(self):
        price = self.cleaned_data.get("starting_price")
        if price is None:
            return 0
        if price < 0:
            raise forms.ValidationError("Starting price cannot be negative.")
        return price

    def save(self, commit=True):
        service = super().save(commit=False)
        if self.store:
            service.store = self.store

        if not service.slug:
            base_slug = slugify(service.name)[:250] or "service"
            slug = base_slug
            counter = 2
            qs = Service.objects.all()
            if service.pk:
                qs = qs.exclude(pk=service.pk)
            while qs.filter(slug=slug).exists():
                slug = f"{base_slug}-{counter}"
                counter += 1
            service.slug = slug

        if commit:
            service.save()
        return service


class AvailabilitySlotForm(forms.ModelForm):
    class Meta:
        model = AvailabilitySlot
        fields = ["service", "start_at", "end_at", "capacity", "is_active"]
        widgets = {
            "service": forms.Select(attrs={"class": "form-select"}),
            "start_at": forms.DateTimeInput(
                attrs={"class": "form-control", "type": "datetime-local"},
                format="%Y-%m-%dT%H:%M",
            ),
            "end_at": forms.DateTimeInput(
                attrs={"class": "form-control", "type": "datetime-local"},
                format="%Y-%m-%dT%H:%M",
            ),
            "capacity": forms.NumberInput(
                attrs={"class": "form-control", "min": "1", "placeholder": "Default: 1"}
            ),
            "is_active": forms.CheckboxInput(attrs={"class": "form-check-input"}),
        }

    def __init__(self, *args, **kwargs):
        self.store = kwargs.pop("store", None)
        super().__init__(*args, **kwargs)
        self.fields["start_at"].input_formats = ["%Y-%m-%dT%H:%M"] # type: ignore
        self.fields["end_at"].input_formats = ["%Y-%m-%dT%H:%M"] # type: ignore
        if self.store:
            self.fields["service"].queryset = Service.objects.filter(store=self.store).order_by("name") # type: ignore


class BulkSlotGeneratorForm(forms.Form):
    """Generates multiple consecutive appointment slots across a date range."""

    service = forms.ModelChoiceField(
        queryset=Service.objects.none(),
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    start_date = forms.DateField(
        widget=forms.DateInput(attrs={"class": "form-control", "type": "date"})
    )
    end_date = forms.DateField(
        widget=forms.DateInput(attrs={"class": "form-control", "type": "date"})
    )
    day_start_time = forms.TimeField(
        initial="09:00",
        widget=forms.TimeInput(attrs={"class": "form-control", "type": "time"}),
    )
    day_end_time = forms.TimeField(
        initial="17:00",
        widget=forms.TimeInput(attrs={"class": "form-control", "type": "time"}),
    )
    slot_duration_minutes = forms.IntegerField(
        min_value=15,
        max_value=720,
        initial=60,
        widget=forms.NumberInput(attrs={"class": "form-control", "min": "15", "step": "15"}),
    )
    break_minutes = forms.IntegerField(
        min_value=0,
        max_value=240,
        initial=0,
        widget=forms.NumberInput(attrs={"class": "form-control", "min": "0", "step": "5"}),
    )
    capacity = forms.IntegerField(
        required=False,
        min_value=1,
        widget=forms.NumberInput(attrs={"class": "form-control", "min": "1", "placeholder": "Default: 1"}),
    )

    def __init__(self, *args, **kwargs):
        self.store = kwargs.pop("store", None)
        super().__init__(*args, **kwargs)
        if self.store:
            self.fields["service"].queryset = Service.objects.filter(store=self.store).order_by("name") # type: ignore

    def clean(self):
        cleaned = super().clean()
        assert cleaned is not None
        start_date = cleaned.get("start_date")
        end_date = cleaned.get("end_date")
        start_time = cleaned.get("day_start_time")
        end_time = cleaned.get("day_end_time")

        if start_date and end_date:
            if end_date < start_date:
                self.add_error("end_date", "End date cannot be earlier than start date.")
            elif (end_date - start_date).days > 31:
                self.add_error("end_date", "Generate up to 31 days at a time.")

        if start_time and end_time and end_time <= start_time:
            self.add_error("day_end_time", "Daily end time must be after daily start time.")

        return cleaned

    def build_slots(self) -> list[AvailabilitySlot]:
        service = self.cleaned_data["service"]
        start_date = self.cleaned_data["start_date"]
        end_date = self.cleaned_data["end_date"]
        day_start = self.cleaned_data["day_start_time"]
        day_end = self.cleaned_data["day_end_time"]
        duration = timedelta(minutes=self.cleaned_data["slot_duration_minutes"])
        buffer = timedelta(minutes=self.cleaned_data["break_minutes"])
        capacity = self.cleaned_data.get("capacity")

        tz = timezone.get_current_timezone()
        now = timezone.now()
        created_candidates: list[AvailabilitySlot] = []

        current_day = start_date
        while current_day <= end_date:
            cursor = timezone.make_aware(datetime.combine(current_day, day_start), tz)
            day_limit = timezone.make_aware(datetime.combine(current_day, day_end), tz)

            while cursor + duration <= day_limit:
                slot_end = cursor + duration
                if cursor > now:
                    overlaps = AvailabilitySlot.objects.filter(
                        service=service,
                        start_at__lt=slot_end,
                        end_at__gt=cursor,
                    ).exists()
                    if not overlaps:
                        created_candidates.append(
                            AvailabilitySlot(
                                service=service,
                                start_at=cursor,
                                end_at=slot_end,
                                capacity=capacity,
                                is_active=True,
                            )
                        )
                cursor = slot_end + buffer
            current_day += timedelta(days=1)

        return created_candidates


class AdvertisementForm(forms.ModelForm):
    class Meta:
        model = Advertisement
        fields = [
            "title",
            "description",
            "banner_image",
            "target_url",
            "start_date",
            "end_date",
            "budget",
            "is_active",
        ]
        widgets = {
            "title": forms.TextInput(
                attrs={"class": "form-control", "placeholder": "e.g. Weekend Fresh Bake Sale — 20% Off"}
            ),
            "description": forms.Textarea(
                attrs={
                    "class": "form-control",
                    "rows": 3,
                    "placeholder": "Short promotional copy displayed with your banner...",
                }
            ),
            "banner_image": forms.ClearableFileInput(
                attrs={"class": "form-control", "accept": "image/*"}
            ),
            "target_url": forms.URLInput(
                attrs={"class": "form-control", "placeholder": "https://... (optional; defaults to your store)"}
            ),
            "start_date": forms.DateTimeInput(
                attrs={"class": "form-control", "type": "datetime-local"},
                format="%Y-%m-%dT%H:%M",
            ),
            "end_date": forms.DateTimeInput(
                attrs={"class": "form-control", "type": "datetime-local"},
                format="%Y-%m-%dT%H:%M",
            ),
            "budget": forms.NumberInput(
                attrs={"class": "form-control", "step": "0.01", "min": "0", "placeholder": "0.00"}
            ),
            "is_active": forms.CheckboxInput(attrs={"class": "form-check-input"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["start_date"].input_formats = ["%Y-%m-%dT%H:%M"] # type: ignore
        self.fields["end_date"].input_formats = ["%Y-%m-%dT%H:%M"] # type: ignore

    def clean(self):
        cleaned = super().clean()
        assert cleaned is not None
        start_date = cleaned.get("start_date")
        end_date = cleaned.get("end_date")
        budget = cleaned.get("budget")

        if start_date and end_date and end_date <= start_date:
            self.add_error("end_date", "End date & time must be after the start date & time.")

        if budget is not None and budget < 0:
            self.add_error("budget", "Budget cannot be negative.")

        return cleaned


class AnnouncementForm(forms.ModelForm):
    class Meta:
        model = Announcement
        fields = [
            "title",
            "content",
            "banner_image",
            "start_date",
            "end_date",
            "is_active",
        ]
        widgets = {
            "title": forms.TextInput(
                attrs={"class": "form-control", "placeholder": "e.g. Extended Friday Hours or New Menu Launch"}
            ),
            "content": forms.Textarea(
                attrs={
                    "class": "form-control",
                    "rows": 4,
                    "placeholder": "Write your announcement details for customers...",
                }
            ),
            "banner_image": forms.ClearableFileInput(
                attrs={"class": "form-control", "accept": "image/*"}
            ),
            "start_date": forms.DateTimeInput(
                attrs={"class": "form-control", "type": "datetime-local"},
                format="%Y-%m-%dT%H:%M",
            ),
            "end_date": forms.DateTimeInput(
                attrs={"class": "form-control", "type": "datetime-local"},
                format="%Y-%m-%dT%H:%M",
            ),
            "is_active": forms.CheckboxInput(attrs={"class": "form-check-input"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["start_date"].input_formats = ["%Y-%m-%dT%H:%M"] # type: ignore
        self.fields["end_date"].input_formats = ["%Y-%m-%dT%H:%M"] # type: ignore

    def clean(self):
        cleaned = super().clean()
        assert cleaned is not None
        start_date = cleaned.get("start_date")
        end_date = cleaned.get("end_date")
        if start_date and end_date and end_date <= start_date:
            self.add_error("end_date", "Expiration date & time must be after the start date & time.")
        return cleaned

class ComplaintForm(forms.ModelForm):
    """Public form for logged-in customers and anonymous visitors."""

    guest_name = forms.CharField(
        max_length=120,
        required=False,
        widget=forms.TextInput(
            attrs={"class": "form-control", "placeholder": "Your Full Name"}
        ),
    )
    guest_email = forms.EmailField(
        required=False,
        widget=forms.EmailInput(
            attrs={"class": "form-control", "placeholder": "user@gmail.com"}
        ),
    )
    store = forms.ModelChoiceField(
        queryset=Store.objects.all(),
        required=False,
        empty_label="Select a store (optional)",
        widget=forms.Select(attrs={"class": "form-control"}),
    )

    class Meta:
        model = Complaint
        fields = [
            "category",
            "priority",
            "store",
            "order",
            "booking",
            "review",
            "subject",
            "description",
            "evidence",
        ]
        widgets = {
            "category": forms.Select(attrs={"class": "form-control"}),
            "priority": forms.Select(attrs={"class": "form-control"}),
            "order": forms.HiddenInput(),
            "booking": forms.HiddenInput(),
            "review": forms.HiddenInput(),
            "subject": forms.TextInput(
                attrs={"class": "form-control", "placeholder": "Brief summary of the issue"}
            ),
            "description": forms.Textarea(
                attrs={
                    "class": "form-control",
                    "rows": 4,
                    "placeholder": "Describe what happened in detail...",
                }
            ),
            "evidence": forms.ClearableFileInput(
                attrs={"class": "form-control", "accept": "image/*,.pdf"}
            ),
        }

    def __init__(self, *args, store=None, user=None, **kwargs):
        self.store = store
        self.user = user
        super().__init__(*args, **kwargs)

        business_type = getattr(self.store, "business_type", "products")

        # Filter categories relevant to the store's business_type
        excluded = {Complaint.Category.STORE_CONDUCT}
        if business_type == "service":
            excluded.add(Complaint.Category.ORDER_ISSUE)
        else:
            excluded.add(Complaint.Category.BOOKING_ISSUE)

        self.fields["category"].choices = [ # type: ignore
            choice for choice in Complaint.Category.choices if choice[0] not in excluded
        ]

        # Only query the transaction table matching this store's business_type
        if self.store is not None:
            if business_type == "service":
                self.fields["order"].queryset = Order.objects.none() # type: ignore
                self.fields["booking"].queryset = ( # type: ignore
                    Booking.objects.filter(service__store=self.store)
                    .select_related("service")
                    .order_by("-created_at")[:100]
                )
            else:
                self.fields["booking"].queryset = Booking.objects.none() # type: ignore
                self.fields["order"].queryset = ( # type: ignore
                    Order.objects.filter(store=self.store).order_by("-created_at")[:100]
                )

            self.fields["review"].queryset = ( # type: ignore
                Review.objects.filter(store=self.store).order_by("-created_at")[:100]
            )
        else:
            self.fields["order"].queryset = Order.objects.none() # type: ignore
            self.fields["booking"].queryset = Booking.objects.none() # type: ignore
            self.fields["review"].queryset = Review.objects.none() # type: ignore

        self.fields["order"].required = False
        self.fields["booking"].required = False
        self.fields["review"].required = False
        self.fields["order"].empty_label = "— None —" # type: ignore
        self.fields["booking"].empty_label = "— None —" # type: ignore
        self.fields["review"].empty_label = "— None —" # type: ignore

    def clean(self):
        cleaned_data = super().clean()
        assert cleaned_data is not None
        store = cleaned_data.get("store")
        order = cleaned_data.get("order")
        booking = cleaned_data.get("booking")
        review = cleaned_data.get("review")

        # Auto-infer store from linked entity if not explicitly selected
        if not store:
            if order and getattr(order, "store", None):
                cleaned_data["store"] = order.store
            elif booking and getattr(getattr(booking, "service", None), "store", None):
                cleaned_data["store"] = booking.service.store
            elif review and getattr(review, "store", None):
                cleaned_data["store"] = review.store

        return cleaned_data

    def save(self, commit=True):
        complaint = super().save(commit=False)

        if self.user and self.user.is_authenticated:
            complaint.reporter = self.user
        else:
            complaint.reporter = None
            guest_name = self.cleaned_data.get("guest_name", "").strip()
            guest_email = self.cleaned_data.get("guest_email", "").strip()
            contact_header = f"[Guest Submission — {guest_name} <{guest_email}>]\n\n"
            complaint.description = contact_header + complaint.description

        if commit:
            complaint.save()
        return complaint


class SellerComplaintForm(forms.ModelForm):
    """Store dashboard form scoped strictly to the seller's active store."""

    SELLER_CATEGORIES = [
        choice
        for choice in Complaint.Category.choices
        if choice[0] != Complaint.Category.STORE_CONDUCT
    ]

    category = forms.ChoiceField(
        choices=SELLER_CATEGORIES,
        widget=forms.Select(attrs={"class": "form-select"}),
    )

    class Meta:
        model = Complaint
        fields = [
            "category",
            "priority",
            "order",
            "booking",
            "review",
            "subject",
            "description",
            "evidence",
        ]
        widgets = {
            "priority": forms.Select(attrs={"class": "form-select"}),
            "order": forms.Select(attrs={"class": "form-select"}),
            "booking": forms.Select(attrs={"class": "form-select"}),
            "review": forms.Select(attrs={"class": "form-select"}),
            "subject": forms.TextInput(
                attrs={
                    "class": "form-control",
                    "placeholder": "e.g., Abusive review on Order #1042 or Payout discrepancy",
                }
            ),
            "description": forms.Textarea(
                attrs={
                    "class": "form-control",
                    "rows": 4,
                    "placeholder": "Provide details, timelines, or relevant reference numbers...",
                }
            ),
            "evidence": forms.ClearableFileInput(
                attrs={"class": "form-control", "accept": "image/*,.pdf"}
            ),
        }

    def __init__(self, *args, store=None, user=None, **kwargs):
        self.store = store
        self.user = user
        super().__init__(*args, **kwargs)

        if self.store is not None:
            self.fields["order"].queryset = ( # type: ignore
                Order.objects.filter(store=self.store).order_by("-created_at")[:100]
            )
            self.fields["booking"].queryset = ( # type: ignore
                Booking.objects.filter(service__store=self.store)
                .select_related("service")
                .order_by("-created_at")[:100]
            )
            self.fields["review"].queryset = ( # type: ignore
                Review.objects.filter(store=self.store).order_by("-created_at")[:100]
            )
        else:
            self.fields["order"].queryset = Order.objects.none() # type: ignore
            self.fields["booking"].queryset = Booking.objects.none() # type: ignore
            self.fields["review"].queryset = Review.objects.none() # type: ignore

        self.fields["order"].required = False
        self.fields["booking"].required = False
        self.fields["review"].required = False
        self.fields["order"].empty_label = "— None —" # type: ignore
        self.fields["booking"].empty_label = "— None —" # type: ignore
        self.fields["review"].empty_label = "— None —" # type: ignore

    def clean(self):
        cleaned_data = super().clean()
        category = cleaned_data.get("category") # type: ignore
        review = cleaned_data.get("review") # type: ignore

        if category == Complaint.Category.REVIEW_ABUSE and not review:
            self.add_error(
                "review",
                "Please select the review you are reporting for abuse.",
            )

        return cleaned_data

    def save(self, commit=True):
        complaint = super().save(commit=False)
        complaint.reporter = self.user
        complaint.store = self.store
        if commit:
            complaint.save()
        return complaint