
from django.utils import timezone

from marketing.models import AdPlacement, Advertisement
from stores.models import BusinessType
from transactions.models import Cart
from marketing.models import Announcement


def navbar_context(request):
    base_live = Advertisement.objects.live() # type: ignore
    # 1. Fetch categories for the navbar dropdowns
    all_categories = BusinessType.objects.all()
    

    # 2. Fetch cart items & subtotal for authenticated users
    cart_items = []
    cart_subtotal = 0
    cart_count = 0
    
    #3. Fetch trendy ads
    trendy_ad = (
        AdPlacement.objects.select_related('advertisement', 'advertisement__store')
            .filter(
                zone=AdPlacement.Zone.TRENDY,
                is_active=True,
                advertisement__in=Advertisement.objects.live(),  # type: ignore
            )
            .order_by('-priority', '-advertisement__created_at')
            .first()
    )
    
    navbar_announcements = Announcement.objects.filter(
        is_active=True,
        end_date__gte=timezone.now()
    )

    if request.user.is_authenticated:
        cart = Cart.objects.filter(customer=request.user).first()
        if cart:
            # Assuming a reverse relation `items` on Cart pointing to CartItem
            cart_items = cart.items.select_related('product').all() # type: ignore
            cart_subtotal = sum(item.product.price * item.quantity for item in cart_items)
            cart_count = sum(item.quantity for item in cart_items)

    return {
        'all_categories': all_categories,
        'navbar_cart_items': cart_items,
        'navbar_cart_subtotal': cart_subtotal,
        'navbar_cart_count': cart_count,
        'trendy_ad': trendy_ad,
        'navbar_announcements': navbar_announcements,
    }