from decimal import Decimal, ROUND_HALF_UP
from django.db import transaction
from transactions.models import Booking, Order
from operations.models import Payout, PayoutItem


@transaction.atomic
def generate_store_payout(store, period_start, period_end):
    subscription = store.subscription
    base_rate = subscription.base_commission_rate

    payout = Payout.objects.create(
        store=store,
        subscription=subscription,
        period_start=period_start,
        period_end=period_end,
        applied_commission_rate=base_rate,
        subscription_fee_deducted=(
            Decimal("0.00")
            if subscription.is_commission_waived(period_end)
            else subscription.plan.monthly_base_fee
        ),
    )

    # 1. Completed orders not yet included in any payout
    orders = Order.objects.filter(
        store=store,
        status="completed",
        created_at__gte=period_start,
        created_at__lt=period_end,
        payout_item__isnull=True,
    )

    for order in orders:
        sale_time = order.created_at
        waived = subscription.is_commission_waived(sale_time)
        rate = Decimal("0.00") if waived else base_rate
        fee = (order.total * rate / Decimal("100")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

        reason = ""
        if waived:
            reason = (
                "free_trial"
                if (subscription.trial_ends_at and sale_time <= subscription.trial_ends_at)
                else "grace_period"
            )

        PayoutItem.objects.create(
            payout=payout,
            order=order,
            gross_amount=order.total,
            commission_rate=rate,
            commission_amount=fee,
            is_waived=waived,
            waiver_reason=reason,
        )

    # 2. Completed bookings not yet included in any payout
    bookings = Booking.objects.filter(
        service__store=store,
        status="completed",
        slot__start_at__gte=period_start,
        slot__start_at__lt=period_end,
        payout_item__isnull=True,
    )

    for booking in bookings:
        sale_time = booking.start_at
        waived = subscription.is_commission_waived(sale_time)
        rate = Decimal("0.00") if waived else base_rate
        amount = booking.service.price  # Adjust if Booking has its own total/price field
        fee = (amount * rate / Decimal("100")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

        reason = ""
        if waived:
            reason = (
                "free_trial"
                if (subscription.trial_ends_at and sale_time <= subscription.trial_ends_at)
                else "grace_period"
            )

        PayoutItem.objects.create(
            payout=payout,
            booking=booking,
            gross_amount=amount,
            commission_rate=rate,
            commission_amount=fee,
            is_waived=waived,
            waiver_reason=reason,
        )

    payout.recalculate_totals()
    return payout