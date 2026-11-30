import pytest
from django.urls import reverse


@pytest.mark.django_db
def test_calendar_marks_free_days(client, service, future_slot):
    response = client.get(
        reverse("bookings:calendar"),
        {"service": service.pk, "month": future_slot.strftime("%Y-%m")},
    )
    html = response.content.decode()
    assert response.status_code == 200
    assert "cal-free" in html
    assert future_slot.strftime("%B %Y") in html


@pytest.mark.django_db
def test_calendar_accepts_service_slug(client, service, open_every_day):
    response = client.get(reverse("bookings:calendar"), {"service": service.slug})
    assert response.status_code == 200


@pytest.mark.django_db
def test_link_mode_slots_send_client_to_booking_page(client, service, future_slot):
    response = client.get(
        reverse("bookings:slots"),
        {"service": service.pk, "date": future_slot.date().isoformat(), "mode": "link"},
    )
    html = response.content.decode()
    assert f"?service={service.slug}&start=" in html


@pytest.mark.django_db
def test_details_hidden_until_time_chosen(client, service, open_every_day):
    html = client.get(reverse("bookings:book"), {"service": service.slug}).content.decode()
    assert 'id="details-step" hidden' in html


@pytest.mark.django_db
def test_preselected_time_shows_details_and_summary(client, service, future_slot):
    html = client.get(
        reverse("bookings:book"), {"service": service.slug, "start": future_slot.isoformat()}
    ).content.decode()
    assert 'id="details-step" hidden' not in html
    assert future_slot.strftime("%H:%M") in html


@pytest.mark.django_db
def test_home_shows_map(client, service, open_every_day):
    html = client.get(reverse("bookings:home")).content.decode()
    assert "google.com/maps?q=" in html
