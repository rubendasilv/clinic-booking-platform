import calendar as pycal
import logging
from datetime import date, datetime, timedelta

from django.contrib import messages
from django.contrib.admin.views.decorators import staff_member_required
from django.core import signing
from django.db import connection
from django.http import Http404, HttpResponse, HttpResponseBadRequest, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from . import actions, analytics, payments
from .forms import BookingForm, RescheduleForm
from .models import Booking, OpeningHours, Product, Service
from .slots import available_slots, bookable_window, opening_for, upcoming_days
from .tokens import make_manage_token, read_manage_token

logger = logging.getLogger(__name__)


def _grouped_services():
    services = Service.objects.filter(is_active=True)
    groups = []
    for value, label in Service.Category.choices:
        items = [s for s in services if s.category == value]
        if items:
            groups.append({"key": value, "label": label, "services": items})
    return groups


# --- Public pages ---


def _from_price(services):
    prices = [s.price for s in services if s.price]
    return min(prices) if prices else None


def _next_free_slot(service):
    """Earliest bookable start time for a service in the next two weeks, or None."""
    if service is None:
        return None
    for day, count, _is_open in upcoming_days(service, count=14):
        if count:
            slots = available_slots(service, day)
            if slots:
                return slots[0]
    return None


def home(request):
    groups = _grouped_services()
    by_key = {g["key"]: g["services"] for g in groups}
    tattoo = by_key.get(Service.Category.TATTOO, [])
    hair = by_key.get(Service.Category.HAIR, [])
    consultation = Service.objects.filter(
        is_active=True, category=Service.Category.CONSULTATION
    ).first()
    return render(
        request,
        "bookings/home.html",
        {
            "consultation": consultation,
            "groups": groups,
            "cal": _month_calendar(consultation) if consultation else None,
            "next_slot": _next_free_slot(consultation),
            "tattoo_sizes": [s for s in tattoo if s.slug.startswith("tattoo-")],
            "tattoo_other": [s for s in tattoo if not s.slug.startswith("tattoo-")],
            "tattoo_from": _from_price(tattoo),
            "hair": hair,
            "hair_from": _from_price(hair),
            "hours": OpeningHours.objects.all(),
        },
    )


def services(request):
    return render(request, "bookings/services.html", {"groups": _grouped_services()})


def products(request):
    return render(
        request, "bookings/products.html", {"products": Product.objects.filter(is_active=True)}
    )


def policies(request):
    return render(request, "bookings/policies.html", {"hours": OpeningHours.objects.all()})


# --- Booking flow ---


def _parse_day(value):
    try:
        return date.fromisoformat(value)
    except (TypeError, ValueError):
        return None


@require_http_methods(["GET", "POST"])
def book(request):
    service = None
    slug = request.GET.get("service") or request.POST.get("service_slug")
    if slug:
        service = Service.objects.filter(slug=slug, is_active=True).first()

    form = BookingForm(request.POST or None, initial={"service": service})
    if request.method == "POST" and form.is_valid():
        data = form.cleaned_data
        service = data["service"]
        customer = actions.upsert_customer(
            first_name=data["first_name"],
            last_name=data["last_name"],
            email=data["email"],
            phone=data["phone"],
            marketing_opt_in=data["marketing_opt_in"],
        )
        try:
            booking = actions.create_booking(
                service=service,
                start=data["start"],
                customer=customer,
                notes=data["notes"],
                campaign=request.session.get("campaign"),
                take_deposit_online=payments.stripe_enabled(),
            )
        except actions.SlotUnavailable as exc:
            form.add_error("start", str(exc))
        else:
            token = make_manage_token(booking)
            if booking.status == Booking.Status.PENDING_PAYMENT:
                try:
                    return redirect(payments.create_deposit_checkout(booking, token))
                except Exception:
                    logger.exception("Stripe checkout failed for booking %s", booking.pk)
                    booking.status = Booking.Status.CONFIRMED
                    booking.save(update_fields=["status"])
                    actions.announce_new_booking(booking)
            return redirect("bookings:success", token=token)
    elif request.method == "POST" and form.cleaned_data.get("service"):
        service = form.cleaned_data["service"]

    selected_start = request.POST.get("start") or request.GET.get("start", "")
    context = {
        "form": form,
        "groups": _grouped_services(),
        "service": service,
        "selected_start": selected_start,
        "selected_label": _slot_label(selected_start),
    }
    if service:
        context["cal"] = _month_calendar(service, _parse_month(selected_start[:7]), selected_start)
    return render(request, "bookings/book.html", context)


def _parse_start(value):
    """An ISO start time as an aware datetime, or None."""
    try:
        dt = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    return timezone.make_aware(dt) if timezone.is_naive(dt) else dt


def _slot_label(value):
    """'Tue 2 Dec, 10:00' for an ISO start time, or '' if it isn't one."""
    dt = _parse_start(value)
    return timezone.localtime(dt).strftime("%a %-d %b, %H:%M") if dt else ""


def _parse_month(value):
    """First day of the month from 'YYYY-MM', or None."""
    try:
        year, month = (int(x) for x in value.split("-")[:2])
        return date(year, month, 1)
    except (AttributeError, TypeError, ValueError):
        return None


def _month_calendar(service, month=None, selected=""):
    """A month grid (Monday first) of bookable days for the calendar picker."""
    earliest, last_day = bookable_window()
    first_ok, last_ok = earliest.date(), last_day
    if month is None:
        # open on the month of the first day with a free time
        month = first_ok.replace(day=1)
        for day, count, _ in upcoming_days(service, count=31):
            if count:
                month = day.replace(day=1)
                break
    month = max(month, first_ok.replace(day=1))
    weeks = []
    for week in pycal.Calendar(firstweekday=0).monthdatescalendar(month.year, month.month):
        row = []
        for day in week:
            cell = {"date": day, "in_month": day.month == month.month, "count": 0, "state": "out"}
            if cell["in_month"] and first_ok <= day <= last_ok:
                if opening_for(day)[0] is None:
                    cell["state"] = "closed"
                else:
                    cell["count"] = len(available_slots(service, day))
                    cell["state"] = "free" if cell["count"] else "full"
            row.append(cell)
        weeks.append(row)
    prev_month = (month - timedelta(days=1)).replace(day=1)
    next_month = (month + timedelta(days=32)).replace(day=1)
    sel = _parse_start(selected)
    return {
        "month": month,
        "weeks": weeks,
        "prev": prev_month if prev_month >= first_ok.replace(day=1) else None,
        "next": next_month if next_month <= last_ok else None,
        "selected_day": timezone.localtime(sel).date() if sel else None,
    }


@require_GET
def days_partial(request):
    """HTMX: date strip for the chosen service."""
    service = get_object_or_404(Service, pk=request.GET.get("service"), is_active=True)
    return render(
        request,
        "bookings/partials/days.html",
        {"service": service, "days": upcoming_days(service)},
    )


@require_GET
def calendar_partial(request):
    """HTMX: month calendar for the chosen service. mode=link sends a picked time to /book/."""
    service = _service_from_request(request)
    mode = "link" if request.GET.get("mode") == "link" else "form"
    selected = request.GET.get("selected", "")
    return render(
        request,
        "bookings/partials/calendar.html",
        {
            "service": service,
            "mode": mode,
            "selected": selected,
            "cal": _month_calendar(service, _parse_month(request.GET.get("month")), selected),
        },
    )


def _service_from_request(request):
    value = request.GET.get("service", "")
    lookup = {"pk": value} if value.isdigit() else {"slug": value}
    return get_object_or_404(Service, is_active=True, **lookup)


@require_GET
def slots_partial(request):
    """HTMX: free times for one service on one day."""
    service = _service_from_request(request)
    day = _parse_day(request.GET.get("date"))
    if day is None:
        return HttpResponseBadRequest("Pick a valid date.")
    exclude = None
    if request.GET.get("token"):
        exclude = _booking_from_token(request.GET["token"])
    slots = available_slots(service, day, exclude_booking=exclude)
    slot_groups = []
    for label, until in (("Morning", 12), ("Afternoon", 17), ("Evening", 24)):
        in_part = [
            s
            for s in slots
            if timezone.localtime(s).hour < until
            and not any(s in group for _, group in slot_groups)
        ]
        if in_part:
            slot_groups.append((label, in_part))
    return render(
        request,
        "bookings/partials/slots.html",
        {
            "service": service,
            "day": day,
            "slots": slots,
            "slot_groups": slot_groups,
            "selected": request.GET.get("selected"),
            "mode": "link" if request.GET.get("mode") == "link" else "form",
        },
    )


def _booking_from_token(token):
    try:
        booking_pk, customer_pk = read_manage_token(token)
    except signing.BadSignature as exc:
        raise Http404("This link is invalid or has expired.") from exc
    return get_object_or_404(
        Booking.objects.select_related("service", "customer"), pk=booking_pk, customer=customer_pk
    )


def success(request, token):
    booking = _booking_from_token(token)
    session_id = request.GET.get("session_id")
    if session_id and not booking.deposit_paid and payments.stripe_enabled():
        # confirm straight away instead of waiting for the webhook
        try:
            paid, _ = payments.session_is_paid(session_id)
            if paid and session_id == booking.stripe_session_id:
                booking = actions.mark_deposit_paid(booking, session_id)
        except Exception:
            logger.exception("Could not verify Stripe session %s", session_id)
    return render(
        request,
        "bookings/success.html",
        {"booking": booking, "token": token, "start": timezone.localtime(booking.start)},
    )


@require_http_methods(["GET", "POST"])
def manage(request, token):
    booking = _booking_from_token(token)
    late = actions.is_late_change(booking)

    if request.method == "POST":
        action = request.POST.get("action")
        try:
            if action == "cancel":
                actions.cancel_booking(booking)
                messages.success(request, "Your booking has been cancelled. We've emailed you.")
            elif action == "reschedule":
                form = RescheduleForm(request.POST)
                if form.is_valid():
                    actions.reschedule_booking(booking, form.cleaned_data["start"])
                    messages.success(request, "Your booking has been moved. We've emailed you.")
                else:
                    messages.error(request, "Choose a new time from the list.")
            elif action == "pay" and booking.status == Booking.Status.PENDING_PAYMENT:
                return redirect(payments.create_deposit_checkout(booking, token))
        except (actions.SlotUnavailable, actions.BookingNotChangeable) as exc:
            messages.error(request, str(exc))
        return redirect("bookings:manage", token=token)

    return render(
        request,
        "bookings/manage.html",
        {
            "booking": booking,
            "token": token,
            "late": late,
            "start": timezone.localtime(booking.start),
            "days": upcoming_days(booking.service) if booking.is_upcoming else [],
        },
    )


# --- Payments ---


@csrf_exempt
@require_POST
def stripe_webhook(request):
    if not payments.stripe_enabled():
        raise Http404
    try:
        event = payments.parse_webhook(request.body, request.headers.get("Stripe-Signature", ""))
    except Exception:
        return HttpResponseBadRequest("Invalid signature")
    if event["type"] == "checkout.session.completed":
        session = event["data"]["object"]
        booking_id = (session.get("metadata") or {}).get("booking_id")
        booking = Booking.objects.filter(pk=booking_id).first()
        if booking and session.get("payment_status") == "paid":
            actions.mark_deposit_paid(booking, session["id"])
    return HttpResponse(status=200)


# --- Owner tools ---


@staff_member_required
def dashboard(request):
    return render(request, "bookings/dashboard.html", analytics.dashboard_stats())


@staff_member_required
def export_bookings(request):
    stamp = timezone.localdate().isoformat()
    return analytics.bookings_csv_response(Booking.objects.all(), f"bookings-{stamp}.csv")


@staff_member_required
def export_services(request):
    return analytics.services_csv_response()


# --- Ops ---


def health(request):
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
        return JsonResponse({"status": "ok", "database": "ok"})
    except Exception:
        return JsonResponse({"status": "error", "database": "unreachable"}, status=503)
