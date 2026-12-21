from django.contrib import admin
from .models import AdPlacement, Advertisement, Announcement

admin.site.register(Announcement)

class AdPlacementInline(admin.TabularInline):
  model = AdPlacement
  extra = 1
  fields = ('zone', 'priority', 'custom_image', 'is_active')


@admin.register(Advertisement)
class AdvertisementAdmin(admin.ModelAdmin):
  list_display = (
      'title',
      'store',
      'ad_type',
      'status',
      'is_active',
      'start_date',
      'end_date',
      'clicks_count',
      'impressions_count',
  )
  list_filter = ('status', 'ad_type', 'is_active', 'start_date', 'end_date')
  search_fields = ('title', 'store__name', 'user__username')
  prepopulated_fields = {'slug': ('title',)}
  readonly_fields = ('clicks_count', 'impressions_count', 'created_at', 'updated_at')
  inlines = [AdPlacementInline]


@admin.register(AdPlacement)
class AdPlacementAdmin(admin.ModelAdmin):
  list_display = ('advertisement', 'zone', 'priority', 'is_active')
  list_filter = ('zone', 'is_active')
  search_fields = ('advertisement__title', 'advertisement__store__name')
  list_editable = ('priority', 'is_active')
  autocomplete_fields = ('advertisement',)
