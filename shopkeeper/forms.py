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

class StoreProfileForm(forms.ModelForm):
    """Used for creating a vendor's single store or editing its public identity."""

    categories = forms.ModelMultipleChoiceField(
        queryset=Category.objects.all(),
        required=False,
        widget=forms.CheckboxSelectMultiple(attrs={"class": "form-check-input"}),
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
        ]
        widgets = {
            "name": forms.TextInput(attrs={"class": "form-control", "placeholder": "e.g. Nova Tech Studio"}),
            "business_type": forms.Select(attrs={"class": "form-select"}),
            "tagline": forms.TextInput(attrs={"class": "form-control", "placeholder": "Short catchy summary (max 160 chars)"}),
            "description": forms.Textarea(attrs={"class": "form-control", "rows": 4, "placeholder": "Tell customers about your business..."}),
            "logo": forms.ClearableFileInput(attrs={"class": "form-control", "accept": "image/*"}),
            "banner": forms.ClearableFileInput(attrs={"class": "form-control", "accept": "image/*"}),
            "contact_phone": forms.TextInput(attrs={"class": "form-control", "placeholder": "+230 5XXX XXXX"}),
            "contact_email": forms.EmailInput(attrs={"class": "form-control", "placeholder": "store@example.com"}),
            "whatsapp": forms.TextInput(attrs={"class": "form-control", "placeholder": "+230 5XXX XXXX"}),
        }

    def __init__(self, *args, **kwargs):
        self.owner = kwargs.pop("owner", None)
        super().__init__(*args, **kwargs)
        self.fields["business_type"].queryset = BusinessType.objects.all() # type: ignore
        # Lock business_type once the store already exists so existing orders/bookings don't mismatch
        if self.instance and self.instance.pk:
            self.fields["business_type"].disabled = True
            self.fields["business_type"].help_text = (
                "Business type is locked after creation. Contact support via Business Verification to request a change."
            )

    def clean_name(self):
        name = self.cleaned_data["name"].strip()
        qs = Store.objects.filter(owner=self.owner, name__iexact=name)
        if self.instance and self.instance.pk:
            qs = qs.exclude(pk=self.instance.pk)
        if qs.exists():
            raise forms.ValidationError("You already have a store with this name.")
        return name


class StoreSettingsForm(forms.ModelForm):
    """
    Operational settings: social links, structured opening hours, fulfillment (products),
    or appointment location & booking availability (services).
    """

    instagram = forms.URLField(
        required=False,
        widget=forms.URLInput(attrs={"class": "form-control", "placeholder": "https://instagram.com/yourhandle"}),
    )
    facebook = forms.URLField(
        required=False,
        widget=forms.URLInput(attrs={"class": "form-control", "placeholder": "https://facebook.com/yourpage"}),
    )
    tiktok = forms.URLField(
        required=False,
        widget=forms.URLInput(attrs={"class": "form-control", "placeholder": "https://tiktok.com/@yourhandle"}),
    )
    website = forms.URLField(
        required=False,
        widget=forms.URLInput(attrs={"class": "form-control", "placeholder": "https://yourwebsite.com"}),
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
                attrs={"class": "form-control", "placeholder": "e.g. ALCHE Campus — Student Hub / Room S101"}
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
                self.fields["pickup_location"].help_text = "Where clients meet you or receive the service."
                self.fields["is_accepting_orders"].label = "Accepting New Bookings"
                self.fields["is_accepting_orders"].help_text = "Switch off to pause new appointment requests during breaks."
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

class PromotionFormMixin(forms.ModelForm):
    DEAL_TYPE_CHOICES = [
        ("normal", "None (Normal Listing)"),
        ("flash_sale", "Flash Sale"),
        ("one_time_deal", "One-Time Deal"),
    ]

    deal_type = forms.ChoiceField(
        choices=DEAL_TYPE_CHOICES,
        initial="normal",
        widget=forms.RadioSelect(attrs={"class": "form-check-input"}),
        required=True,
        label="Promotion Type",
    )

    class Meta:
        widgets = {
            "price_cut": forms.NumberInput(
                attrs={
                    "class": "form-control",
                    "step": "0.01",
                    "min": "0",
                    "placeholder": "e.g. 1500.00 (original higher price)",
                }
            ),
            "flash_sale_end": forms.DateTimeInput(
                attrs={"class": "form-control", "type": "datetime-local"},
                format="%Y-%m-%dT%H:%M",
            ),
            "one_time_deal_end": forms.DateTimeInput(
                attrs={"class": "form-control", "type": "datetime-local"},
                format="%Y-%m-%dT%H:%M",
            ),
            "one_time_deal_label": forms.TextInput(
                attrs={
                    "class": "form-control",
                    "placeholder": "e.g. Only 1 Available, Exclusive Offer",
                }
            ),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        # Ensure datetime-local inputs parse/display properly on edit
        for dt_field in ("flash_sale_end", "one_time_deal_end"):
            if dt_field in self.fields:
                self.fields[dt_field].input_formats = ["%Y-%m-%dT%H:%M"] # type: ignore
                self.fields[dt_field].required = False

        for opt_field in ("price_cut", "one_time_deal_label"):
            if opt_field in self.fields:
                self.fields[opt_field].required = False

        # Pre-select the right radio button when editing an existing item
        if self.instance and self.instance.pk:
            if self.instance.is_flash_sale:
                self.fields["deal_type"].initial = "flash_sale"
            elif self.instance.is_one_time_deal:
                self.fields["deal_type"].initial = "one_time_deal"
            else:
                self.fields["deal_type"].initial = "normal"

    def _get_base_price(self, cleaned_data):
        raise NotImplementedError

    def clean(self):
        cleaned_data = super().clean()
        assert cleaned_data is not None
        deal_type = cleaned_data.get("deal_type", "normal")
        price_cut = cleaned_data.get("price_cut")
        base_price = self._get_base_price(cleaned_data) or 0
        now = timezone.now()

        if deal_type == "flash_sale":
            flash_sale_end = cleaned_data.get("flash_sale_end")
            if not flash_sale_end:
                self.add_error("flash_sale_end", "Please set an end date and time for the flash sale.")
            elif flash_sale_end <= now:
                self.add_error("flash_sale_end", "Flash sale end date must be in the future.")

        elif deal_type == "one_time_deal":
            one_time_deal_end = cleaned_data.get("one_time_deal_end")
            if one_time_deal_end and one_time_deal_end <= now:
                self.add_error("one_time_deal_end", "One-time deal end date must be in the future.")

        if deal_type in ("flash_sale", "one_time_deal"):
            if price_cut is not None and price_cut > 0 and price_cut <= base_price:
                self.add_error(
                    "price_cut",
                    "Original price (price cut) must be greater than the sale/starting price.",
                )

        return cleaned_data

    def _apply_deal_fields(self, instance):
        deal_type = self.cleaned_data.get("deal_type", "normal")
        if deal_type == "flash_sale":
            instance.is_flash_sale = True
            instance.is_one_time_deal = False
            instance.one_time_deal_end = None
            instance.one_time_deal_label = ""
        elif deal_type == "one_time_deal":
            instance.is_flash_sale = False
            instance.flash_sale_end = None
            instance.is_one_time_deal = True
        else:
            instance.is_flash_sale = False
            instance.flash_sale_end = None
            instance.is_one_time_deal = False
            instance.one_time_deal_end = None
            instance.one_time_deal_label = ""
            instance.price_cut = 0


class ProductForm(PromotionFormMixin):
    class Meta(PromotionFormMixin.Meta):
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
            # Promotion fields
            "price_cut",
            "flash_sale_end",
            "one_time_deal_end",
            "one_time_deal_label",
        ]
        widgets = {
            **PromotionFormMixin.Meta.widgets,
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

        if self.store and self.store.categories.exists():
            self.fields["category"].queryset = self.store.categories.all()  # type: ignore
        else:
            self.fields["category"].queryset = Category.objects.all()  # type: ignore
        self.fields["category"].empty_label = "— Uncategorized —"  # type: ignore

    def _get_base_price(self, cleaned_data):
        return cleaned_data.get("price")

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

        self._apply_deal_fields(product)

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


class ServiceForm(PromotionFormMixin):
    class Meta(PromotionFormMixin.Meta):
        model = Service
        fields = [
            "name",
            "category",
            "starting_price",
            "image",
            "description",
            "is_available",
            "is_featured",
            # Promotion fields
            "price_cut",
            "flash_sale_end",
            "one_time_deal_end",
            "one_time_deal_label",
        ]
        widgets = {
            **PromotionFormMixin.Meta.widgets,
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
            self.fields["category"].queryset = self.store.categories.all()  # type: ignore
        else:
            self.fields["category"].queryset = Category.objects.all()  # type: ignore
        self.fields["category"].empty_label = "— Uncategorized —"  # type: ignore

    def _get_base_price(self, cleaned_data):
        return cleaned_data.get("starting_price")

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

        self._apply_deal_fields(service)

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