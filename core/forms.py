from django import forms
from operations.models import Complaint
from stores.models import Store


class ComplaintForm(forms.ModelForm):
    # Extra fields shown only when the user is not logged in
    guest_name = forms.CharField(
        max_length=120,
        required=False,
        widget=forms.TextInput(attrs={"class": "form-control", "placeholder": "Your Full Name"}),
    )
    guest_email = forms.EmailField(
        required=False,
        widget=forms.EmailInput(attrs={"class": "form-control", "placeholder": "user@gmail.com"}),
    )

    # Optional human-friendly reference inputs (or hidden IDs passed via URL)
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

    def __init__(self, *args, user=None, **kwargs):
        self.user = user
        super().__init__(*args, **kwargs)

        # Require contact details if the submitter is anonymous
        if not (self.user and self.user.is_authenticated):
            self.fields["guest_name"].required = True
            self.fields["guest_email"].required = True
        else:
            self.fields.pop("guest_name")
            self.fields.pop("guest_email")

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
            elif booking and getattr(booking, "store", None):
                cleaned_data["store"] = booking.store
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


class ContactForm(forms.Form):
    name = forms.CharField(
        max_length=120,
        widget=forms.TextInput(attrs={
            "class": "form-control",
            "placeholder": "Your Full Name",
        }),
    )
    email = forms.EmailField(
        widget=forms.EmailField().widget.__class__(attrs={
            "class": "form-control",
            "placeholder": "you@example.com",
        }),
    )
    subject = forms.CharField(
        max_length=140,
        widget=forms.TextInput(attrs={
            "class": "form-control",
            "placeholder": "How can we help?",
        }),
    )
    message = forms.CharField(
        widget=forms.Textarea(attrs={
            "class": "form-control",
            "placeholder": "Write your message...",
            "rows": 4,
        }),
    )