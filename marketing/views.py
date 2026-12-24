from django.core.paginator import Paginator
from django.db.models import F, Q
from django.shortcuts import get_object_or_404, render
from django.utils import timezone
from .models import Advertisement


# ==========================================
# 1. ADVERTISEMENT VIEWS
# ==========================================

def advertisement_list(request):
    now = timezone.now()
    ad_type = request.GET.get('type', '').strip().lower()
    query = request.GET.get('q', '').strip()

    ads = (
        Advertisement.objects.filter(
            status=Advertisement.Status.ACTIVE,
            is_active=True,
            start_date__lte=now,
            end_date__gte=now,
        )
        .select_related('store')
        .prefetch_related('placements')
        .order_by('-created_at')
    )

    type_labels = dict(Advertisement.AdType.choices)
    if ad_type in type_labels:
        ads = ads.filter(ad_type=ad_type)
        selected_type_label = type_labels[ad_type]
    else:
        ad_type = ''
        selected_type_label = 'All Types'

    if query:
        ads = ads.filter(
            Q(title__icontains=query)
            | Q(description__icontains=query)
            | Q(store__name__icontains=query)
        )

    paginator = Paginator(ads, 12)
    page_obj = paginator.get_page(request.GET.get('page'))

    context = {
        'advertisements': page_obj,
        'page_obj': page_obj,
        'ad_types': Advertisement.AdType.choices,
        'selected_type': ad_type,
        'selected_type_label': selected_type_label,
        'search_query': query,
    }
    return render(request, 'marketing/ad_list.html', context)


def advertisement_detail(request, slug):
    now = timezone.now()
    ad = get_object_or_404(
        Advertisement.objects.select_related('store').prefetch_related('placements'),
        slug=slug,
        status=Advertisement.Status.ACTIVE,
        is_active=True,
    )

    # Track impression atomically
    Advertisement.objects.filter(pk=ad.pk).update(
        impressions_count=F('impressions_count') + 1
    )

    related_ads = (
        Advertisement.objects.filter(
            status=Advertisement.Status.ACTIVE,
            is_active=True,
            start_date__lte=now,
            end_date__gte=now,
            ad_type=ad.ad_type,
        )
        .exclude(pk=ad.pk)
        .select_related('store')
        .order_by('-created_at')[:4]
    )

    context = {
        'ad': ad,
        'related_ads': related_ads,
        'is_live': ad.start_date <= now <= ad.end_date,
    }
    return render(request, 'marketing/ad_detail.html', context)
  