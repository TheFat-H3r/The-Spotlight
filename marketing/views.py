from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db.models import F, Q
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from stores.models import Store
from .models import Advertisement, Announcement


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
  
  
# ==========================================
# 2. ANNOUNCEMENT VIEWS
# ==========================================

def announcement_list(request):
  
  announcements = Announcement.objects.filter(is_active=True).order_by('-created_at')
  context = {'announcements': announcements}
  return render(request, 'marketing/announcement_list.html', context)


def announcement_detail(request, slug):
  
  announcement = get_object_or_404(Announcement, slug=slug, is_active=True)
  context = {'announcement': announcement}
  return render(request, 'marketing/announcement_detail.html', context)


@login_required
def announcement_create(request):
  
  user_stores = Store.objects.filter(vendor__user=request.user)

  if request.method == 'POST':
    title = request.POST.get('title')
    content = request.POST.get('content')
    start_date = request.POST.get('start_date') or None
    end_date = request.POST.get('end_date') or None
    store_id = request.POST.get('store_id')
    banner_image = request.FILES.get('banner_image')

    store = user_stores.filter(id=store_id).first() if store_id else None

    Announcement.objects.create(
        user=request.user,
        store=store,
        title=title,
        content=content,
        start_date=start_date,
        end_date=end_date,
        banner_image=banner_image,
        is_active=True
    )
    return redirect('announcement-list')

  context = {'user_stores': user_stores}
  return render(request, 'marketing/announcement_form.html', context)


@login_required
def announcement_update(request, slug):
  
  announcement = get_object_or_404(Announcement, slug=slug, user=request.user)
  user_stores = Store.objects.filter(vendor__user=request.user)

  if request.method == 'POST':
    announcement.title = request.POST.get('title', announcement.title)
    announcement.content = request.POST.get('content', announcement.content)
    
    store_id = request.POST.get('store_id')
    announcement.store = user_stores.filter(id=store_id).first() if store_id else None

    if 'banner_image' in request.FILES:
      announcement.banner_image = request.FILES['banner_image']

    announcement.save()
    return redirect('announcement-detail', slug=announcement.slug)

  context = {'announcement': announcement, 'user_stores': user_stores}
  return render(request, 'marketing/announcement_form.html', context)


@login_required
def announcement_delete(request, slug):
  
  announcement = get_object_or_404(Announcement, slug=slug, user=request.user)
  if request.method == 'POST':
    announcement.delete()
    return redirect('announcement-list')

  context = {'announcement': announcement}
  return render(request, 'marketing/announcement_confirm_delete.html', context)