from typing import TYPE_CHECKING

from django.conf import settings
from django.db import models
from django.utils import timezone
from django.utils.text import slugify
from stores.models import Store
from cloudinary.models import CloudinaryField


class AdvertisementQuerySet(models.QuerySet):
  def live(self):
    now = timezone.now()
    return self.filter(
        is_active=True,
        status=Advertisement.Status.ACTIVE,
        start_date__lte=now,
        end_date__gte=now,
    )


class Advertisement(models.Model):
  class Status(models.TextChoices):
    PENDING = 'pending', 'Pending Approval'
    ACTIVE = 'active', 'Active'
    PAUSED = 'paused', 'Paused'
    EXPIRED = 'expired', 'Expired'
    REJECTED = 'rejected', 'Rejected'

  class AdType(models.TextChoices):
    PRODUCT = 'product', 'Product'
    SERVICE = 'service', 'Service'
    OFFER = 'offer', 'Offer'

  user = models.ForeignKey(
      settings.AUTH_USER_MODEL,
      on_delete=models.CASCADE,
      related_name='advertisements',
  )
  store = models.ForeignKey(
      Store,
      on_delete=models.CASCADE,
      related_name='advertisements',
  )

  # Categorization (needed for your specific random-ad spaces)
  ad_type = models.CharField(
      max_length=20,
      choices=AdType.choices,
      default=AdType.PRODUCT,
      db_index=True,
  )

  # Ad Content Details
  title = models.CharField(max_length=200)
  slug = models.SlugField(max_length=220, unique=True, blank=True)
  description = models.TextField(blank=True)
  button_text = models.TextField(max_length=15, blank=True, help_text="display button eg. Claim Offer")
  banner_image = CloudinaryField('image', folder='ads/banners', blank=True, null=True)
  target_url = models.URLField(blank=True)
  is_active = models.BooleanField(default=True)

  # Scheduling & Budget
  start_date = models.DateTimeField()
  end_date = models.DateTimeField()
  budget = models.DecimalField(max_digits=10, decimal_places=2, default=0.00)

  # Status & Metrics
  status = models.CharField(
      max_length=20,
      choices=Status.choices,
      default=Status.PENDING,
      db_index=True,
  )
  clicks_count = models.PositiveIntegerField(default=0)
  impressions_count = models.PositiveIntegerField(default=0)

  created_at = models.DateTimeField(auto_now_add=True)
  updated_at = models.DateTimeField(auto_now=True)

  objects = AdvertisementQuerySet.as_manager()

  class Meta:
    ordering = ['-created_at']
    indexes = [
        models.Index(fields=['status', 'is_active', 'start_date', 'end_date']),
        models.Index(fields=['ad_type', 'status', 'is_active']),
    ]

  def __str__(self):
    return f'{self.title} - {self.store.name} ({self.get_ad_type_display()})' # type: ignore

  def save(self, *args, **kwargs):
    if not self.slug:
      base = slugify(self.title)[:200] or 'advertisement'
      slug, n = base, 2
      while Advertisement.objects.filter(slug=slug).exclude(pk=self.pk).exists():
        slug = f'{base}-{n}'
        n += 1
      self.slug = slug
    super().save(*args, **kwargs)


class AdPlacement(models.Model):
  class Zone(models.TextChoices):
    SLIDER = 'slider', 'Main Slider (All Ads)'
    SPECIAL_1 = 'special_1', 'Special Space 1 (2 Ads)'
    SPECIAL_2 = 'special_2', 'Special Space 2 (2 Ads)'
    RANDOM_POOL = 'random_pool', 'Random Space (By Type: Product/Service/Offer)'
    TRENDY = 'trendy', 'Trendy Space (1 Ad)'

  advertisement = models.ForeignKey(
      Advertisement,
      on_delete=models.CASCADE,
      related_name='placements',
  )
  zone = models.CharField(max_length=20, choices=Zone.choices, db_index=True)
  priority = models.PositiveSmallIntegerField(
      default=0,
      help_text='Higher number appears first (useful for Special/Trendy).',
  )
  # Optional: allow per-slot image dimensions if your slider & special boxes differ
  custom_image = CloudinaryField('image', folder='ads/placements', blank=True, null=True)
  is_active = models.BooleanField(default=True)

  class Meta:
    constraints = [
        models.UniqueConstraint(
            fields=['advertisement', 'zone'],
            name='unique_ad_per_zone',
        )
    ]
    ordering = ['-priority', '-id']
    indexes = [
        models.Index(fields=['zone', 'is_active', '-priority']),
    ]

  def __str__(self):
    return f'{self.advertisement.title} -> {self.get_zone_display()}' # type: ignore

class Announcement(models.Model):
  # Foreign Keys linking user and store
  user = models.ForeignKey(
      settings.AUTH_USER_MODEL,
      on_delete=models.CASCADE,
      related_name='announcements',
      help_text='The user who created the announcement.',
  )
  store = models.ForeignKey(
      Store,
      on_delete=models.CASCADE,
      related_name='announcements',
      null=True,
      blank=True,
      help_text='The store associated with this announcement (leave blank for platform-wide).',
  )

  # Content Details
  title = models.CharField(max_length=200)
  slug = models.SlugField(max_length=220, unique=True, blank=True)
  content = models.TextField()
  banner_image = CloudinaryField('image', folder='announcements', blank=True, null=True)

  # Visibility & Scheduling
  is_active = models.BooleanField(default=True)
  start_date = models.DateTimeField(null=True, blank=True, help_text='When the announcement goes live.')
  end_date = models.DateTimeField(null=True, blank=True, help_text='When the announcement expires.')

  created_at = models.DateTimeField(auto_now_add=True)
  updated_at = models.DateTimeField(auto_now=True)

  class Meta:
    ordering = ['-created_at']
    indexes = [
        models.Index(fields=['is_active', 'start_date', 'end_date']),
    ]

  def __str__(self):
    target = self.store.name if self.store else 'Platform-wide'
    return f'{self.title} ({target})'

  def save(self, *args, **kwargs):
    # Auto-generate a unique slug from the title if not provided
    if not self.slug:
      base = slugify(self.title)[:200] or 'announcement'
      slug, n = base, 2
      while Announcement.objects.filter(slug=slug).exclude(pk=self.pk).exists():
        slug = f'{base}-{n}'
        n += 1
      self.slug = slug
    super().save(*args, **kwargs)