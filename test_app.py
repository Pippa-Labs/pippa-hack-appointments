"""Tests for Appointment Booker, an app that acts for people (docs/ACTION_APPS.md).

The `fake_actions` fixture (conftest.py) plays Pippa: its consent card, the
person's made-up details and its confirmation card. `fake_sandbox` is Pippa's
booking sandbox in this process. No test opens a socket.
"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

sdk = pytest.importorskip("pippa_agentapp_sdk")
if not hasattr(sdk, "SCOPES"):
    pytest.skip(f"Appointment Booker acts for people, which needs Pippa SDK 0.3.0 or later "
                f"(this one is {getattr(sdk, '__version__', 'older')})", allow_module_level=True)

from app import App, CannotBook, MissingDetail, SandboxUnavailable, UnknownProvider  # noqa: E402

#: A Friday morning in December, by the platform's clock.
NOW = datetime(2026, 12, 4, 10, 0, tzinfo=timezone.utc)
DAY = "2026-12-07"                                   # a Monday
HAIRCUT = {"service": "haircut", "provider": "A Cut Above", "date": DAY}
SANDBOX_HOST = "sandbox.getpippa.ai"




def free_times(fake_actions, fake_sandbox, provider="cut-above", service="haircut", day=DAY) -> list[str]:
    """The times the sandbox has free, asked directly (not through the app)."""
    if fake_actions.platform is None:
        fake_actions.setup(App(), start=NOW)
    return fake_sandbox.get(f"/v1/providers/{provider}/slots", {"date": day, "service": service}).json()["slots"]


def taken_time(free: list[str]) -> str:
    every = [f"{hour:02d}:{minute:02d}" for hour in range(9, 17) for minute in (0, 30)]
    return next(t for t in every if t not in free)


# ── a provider the person names ──────────────────────────────────────────────


def test_it_proposes_an_appointment_and_nothing_is_booked_before_confirm(fake_actions, fake_sandbox):
    at = free_times(fake_actions, fake_sandbox)[0]
    run = fake_actions.run(App(), "appointments.book", {**HAIRCUT, "time": at}, now=NOW)
    assert run.status == "completed"
    assert run.result.data == {"status": "waiting_for_confirm", "provider": "A Cut Above", "service": "Haircut",
                               "date": DAY, "time": at}
    assert run.proposal is not None and run.proposal.action == "book_appointment"
    assert fake_sandbox.appointments() == []


def test_confirm_books_it_once_and_pippa_says_so(fake_actions, fake_sandbox):
    at = free_times(fake_actions, fake_sandbox)[0]
    fake_actions.run(App(), "appointments.book", {**HAIRCUT, "time": at}, now=NOW)
    done = fake_actions.confirm()
    assert done.state == "succeeded" and done.http_status == 201
    assert done.result_text.startswith("Done: Book an appointment - CUT-")
    assert done.result_text.endswith(f"(A Cut Above, {DAY}, {at})")
    [appointment] = fake_sandbox.appointments()
    assert appointment["service"] == "haircut" and appointment["time"] == at
    assert not fake_actions.confirm().executed and len(fake_sandbox.appointments()) == 1


def test_the_card_shows_name_and_email_filled_in_by_pippa_and_no_town(fake_actions, fake_sandbox):
    at = free_times(fake_actions, fake_sandbox)[0]
    fake_actions.run(App(), "appointments.book", {**HAIRCUT, "time": at}, now=NOW)
    card = fake_actions.card()
    assert card["title"] == "Book an appointment" and card["irreversible"] is True
    fields = {field["key"]: field for field in card["fields"]}
    assert fields["provider_id"]["value"] == "cut-above"
    assert fields["email"]["label"] == "Your email address"
    assert fields["email"]["value"] == fake_actions.profile["email"]
    assert fields["name"]["value"] == fake_actions.profile["name"]
    assert "location" not in {field["scope"] for field in card["fields"]}


def test_a_named_provider_needs_no_town(fake_actions, fake_sandbox):
    fake_actions.mode = "none"
    at = free_times(fake_actions, fake_sandbox)[0]
    run = fake_actions.run(App(), "appointments.book", {**HAIRCUT, "time": at}, now=NOW)
    assert run.status == "needs_consent" and run.consent.scopes == ("name", "email")
    fake_actions.decide("always")
    run = fake_actions.run(App(), "appointments.book", {**HAIRCUT, "time": at}, now=NOW)
    assert run.proposal is not None
    # `fake_actions.granted` is the setting made before the first run; what the
    # person has allowed since lives on the platform.
    assert fake_actions.platform.granted == {"name", "email"}


def test_the_app_never_sees_the_persons_details(fake_actions, fake_sandbox):
    at = free_times(fake_actions, fake_sandbox)[0]
    run = fake_actions.run(App(), "appointments.book", {"service": "haircut", "city": "London", "date": DAY,
                                                        "time": at}, now=NOW)
    assert run.proposal is not None
    said = repr(run.result) + repr(fake_actions.ops)
    for value in fake_actions.profile.values():
        assert value not in said


def test_dont_allow_shares_nothing(fake_actions, fake_sandbox):
    fake_actions.mode = "none"
    at = free_times(fake_actions, fake_sandbox)[0]
    fake_actions.run(App(), "appointments.book", {**HAIRCUT, "time": at}, now=NOW)
    fake_actions.decide("deny")
    assert fake_actions.history == [] and fake_sandbox.appointments() == []


def test_cancel_on_the_card_sends_nothing(fake_actions, fake_sandbox):
    at = free_times(fake_actions, fake_sandbox)[0]
    fake_actions.run(App(), "appointments.book", {**HAIRCUT, "time": at}, now=NOW)
    assert fake_actions.cancel() == "cancelled"
    assert fake_sandbox.appointments() == []


def test_a_card_left_too_long_expires(fake_actions, fake_sandbox):
    at = free_times(fake_actions, fake_sandbox)[0]
    fake_actions.run(App(), "appointments.book", {**HAIRCUT, "time": at}, now=NOW)
    fake_actions.advance(301)
    assert fake_actions.confirm().state == "expired" and fake_sandbox.appointments() == []


@pytest.mark.parametrize("written", ["a cut above", "Cut Above", "cut-above", "A CUT ABOVE in Islington"])
def test_the_provider_is_found_however_its_name_is_written(fake_actions, fake_sandbox, written):
    at = free_times(fake_actions, fake_sandbox)[0]
    run = fake_actions.run(App(), "appointments.book", {**HAIRCUT, "provider": written, "time": at}, now=NOW)
    assert run.result.data["provider"] == "A Cut Above" and run.proposal is not None


def test_a_named_provider_with_no_service_gets_its_first_one(fake_actions, fake_sandbox):
    at = free_times(fake_actions, fake_sandbox, provider="sleepy-surgery", service="appointment")[0]
    run = fake_actions.run(App(), "appointments.book",
                           {"provider": "Sleepy Surgery", "date": DAY, "time": at}, now=NOW)
    assert run.result.data["service"] == "GP appointment" and run.proposal is not None   # 12 s answers: in time


def test_a_service_the_provider_does_not_offer_is_said(fake_actions, fake_sandbox):
    with pytest.raises(CannotBook) as raised:
        fake_actions.run(App(), "appointments.book", {**HAIRCUT, "service": "dentist", "time": "10:00"}, now=NOW)
    assert raised.value.user_message == "A Cut Above offers haircut or colour, not dentist."


def test_an_unknown_provider_is_said_plainly(fake_actions):
    with pytest.raises(UnknownProvider) as raised:
        fake_actions.run(App(), "appointments.book", {**HAIRCUT, "provider": "Snip Snap", "time": "10:00"}, now=NOW)
    assert raised.value.user_message == "I couldn't find a provider called Snip Snap in Pippa's booking sandbox."


# ── a provider in the city or area the person names ──────────────────────────


def test_with_no_provider_named_it_looks_in_the_city_the_person_names(fake_actions, fake_sandbox):
    fake_actions.mode = "none"
    at = free_times(fake_actions, fake_sandbox, provider="bend-physio", service="assessment")[0]
    question = {"service": "physio", "city": "Manchester", "date": DAY, "time": at}
    run = fake_actions.run(App(), "appointments.book", question, now=NOW)
    # One consent card, for the booking's details only: the search sent nothing of theirs.
    assert run.status == "needs_consent" and set(run.consent.scopes) == {"name", "email"}
    fake_actions.decide("always")
    run = fake_actions.run(App(), "appointments.book", question, now=NOW)
    assert run.result.data["provider"] == "Bend Physio" and run.result.data["service"] == "Assessment"
    assert run.proposal is not None
    searches = [body for op, body in fake_actions.ops if op == "http" and "/v1/providers?" in body["url"]
                and "kind=physio" in body["url"]]
    assert len(searches) == 2           # once before the consent card, once in the run after it
    assert all(s["url"].endswith("?kind=physio&city=Manchester") and "query" not in s for s in searches)
    assert [row["kind"] for row in fake_actions.history] == []      # nothing shared until a Confirm


def test_the_persons_saved_town_is_never_used(fake_actions, fake_sandbox):
    # A lookup carries none of the person's details (DESIGN A5.1): the saved
    # town plays no part; the city the person names decides.
    fake_actions.profile = {**fake_actions.PROFILE, "location": "Manchester"}
    at = free_times(fake_actions, fake_sandbox, provider="flaky-clinic", service="assessment")[0]
    run = fake_actions.run(App(), "appointments.book",
                           {"service": "physio", "city": "Leeds", "date": DAY, "time": at}, now=NOW)
    assert run.result.data["provider"] == "Flaky Clinic"
    assert "Manchester" not in repr(fake_actions.ops)


def test_with_no_provider_and_no_city_it_asks_where(fake_actions):
    with pytest.raises(MissingDetail) as raised:
        fake_actions.run(App(), "appointments.book", {"service": "physio", "date": DAY, "time": "10:00"}, now=NOW)
    assert raised.value.user_message == ("Which town or area should I look in? Say one, such as London, or name "
                                         "the provider.")
    assert fake_actions.ops == []


def test_no_provider_in_the_city_says_where_there_are(fake_actions, fake_sandbox):
    run = fake_actions.run(App(), "appointments.book",
                           {"service": "physio", "city": "Brighton", "date": DAY, "time": "10:00"}, now=NOW)
    assert run.status == "completed" and run.proposal is None
    assert run.result.data == {"status": "none_nearby", "service": "Assessment", "date": DAY,
                               "other_providers": ["Bend Physio (Manchester)", "Flaky Clinic (Leeds)"]}
    assert run.result.narrative == ("There is no physio in Brighton in Pippa's booking sandbox. There is "
                                    "Bend Physio (Manchester) or Flaky Clinic (Leeds): name one to book it there.")
    assert fake_actions.consent_requests == []


def test_a_lookup_never_carries_a_reference(fake_actions):
    # Your app never sees a person's details, and they only ever leave Pippa
    # inside a request the person confirmed on Pippa's card.
    class NearMe(App):
        def _providers(self, call, params):
            return super()._providers(call, {**params, "city": call.data.ref("email")})

    with pytest.raises(sdk.RequestNotAllowed) as raised:
        fake_actions.run(NearMe(), "appointments.book",
                         {"service": "physio", "city": "Leeds", "date": DAY, "time": "10:00"}, now=NOW)
    assert raised.value.detail == "reference_in_lookup"
    assert fake_actions.history == [] and fake_actions.lookups == []


# ── answers that are not an appointment ──────────────────────────────────────


def test_a_taken_time_offers_the_free_ones(fake_actions, fake_sandbox):
    free = free_times(fake_actions, fake_sandbox)
    run = fake_actions.run(App(), "appointments.book", {**HAIRCUT, "time": taken_time(free)}, now=NOW)
    assert run.result.data["status"] == "unavailable" and run.proposal is None
    assert run.result.data["free_times"] == free[:6]
    assert fake_actions.consent_requests == []


def test_with_no_time_it_offers_the_free_times(fake_actions, fake_sandbox):
    free = free_times(fake_actions, fake_sandbox)
    run = fake_actions.run(App(), "appointments.book", HAIRCUT, now=NOW)
    assert run.result.data["status"] == "pick_a_time" and run.result.data["free_times"] == free[:12]
    assert run.proposal is None


def test_a_provider_with_no_free_slots_says_it_is_fully_booked(fake_actions, fake_sandbox):
    run = fake_actions.run(App(), "appointments.book",
                           {"service": "consultation", "provider": "Always Busy Clinic", "date": DAY,
                            "time": "10:00"}, now=NOW)
    assert run.result.data["status"] == "fully_booked" and run.proposal is None
    assert run.result.narrative == ("Always Busy Clinic has no free time for a consultation on Monday 7 December: "
                                    "it is fully booked that day.")


@pytest.mark.parametrize("inputs, said", [
    ({"date": DAY, "time": "10:00"}, "What is the appointment for?"),
    ({"service": "massage", "date": DAY, "time": "10:00"}, "I can book a haircut, a physio, a dentist or a vet"),
    ({"service": "haircut", "provider": "A Cut Above", "time": "10:00"}, "Which day?"),
    ({"service": "haircut", "provider": "A Cut Above", "date": "Monday", "time": "10:00"}, "Which day?"),
    ({"service": "haircut", "provider": "A Cut Above", "date": DAY, "time": "10am"}, "What time?"),
])
def test_a_missing_input_says_what_to_type(fake_actions, inputs, said):
    with pytest.raises(MissingDetail) as raised:
        fake_actions.run(App(), "appointments.book", inputs, now=NOW)
    assert raised.value.user_message.startswith(said)
    assert fake_actions.ops == []


@pytest.mark.parametrize("inputs, said", [
    ({**HAIRCUT, "date": "2026-12-01", "time": "10:00"}, "That day has already passed."),
    ({**HAIRCUT, "date": "2027-03-01", "time": "10:00"}, "Appointments here can be booked up to 60 days ahead."),
    ({**HAIRCUT, "time": "10:15"}, "Appointments here start on the hour or the half hour"),
])
def test_an_appointment_the_sandbox_would_refuse_is_said_before_any_lookup(fake_actions, inputs, said):
    with pytest.raises(CannotBook) as raised:
        fake_actions.run(App(), "appointments.book", inputs, now=NOW)
    assert raised.value.user_message.startswith(said)
    assert fake_actions.ops == []


def test_picked_by_name_it_answers_the_same(fake_actions, fake_sandbox):
    at = free_times(fake_actions, fake_sandbox)[0]
    run = fake_actions.run(App(), "appointments.book", {**HAIRCUT, "time": at}, now=NOW, explicit=True)
    assert run.result.data["status"] == "waiting_for_confirm"


# ── when the sandbox fails ───────────────────────────────────────────────────


def test_a_sandbox_that_is_down_says_try_again(fake_actions):
    fake_actions.destinations = {SANDBOX_HOST: lambda request: (500, {"error": {"code": "internal_error",
                                                                               "message": "down"}})}
    with pytest.raises(SandboxUnavailable) as raised:
        fake_actions.run(App(), "appointments.book", {**HAIRCUT, "time": "10:00"}, now=NOW)
    assert raised.value.retryable is True


def test_a_sandbox_that_never_answers_reaches_pippa_with_its_sentence(fake_actions, fake_sandbox):
    def no_slots_answer(request):
        if "/slots" in request.url:
            raise TimeoutError("no answer")
        return fake_sandbox(request)

    fake_actions.destinations = {SANDBOX_HOST: no_slots_answer}
    with pytest.raises(sdk.DestinationTimeout):
        fake_actions.run(App(), "appointments.book", {**HAIRCUT, "time": "10:00"}, now=NOW)


def test_a_booking_system_that_fails_on_confirm_is_never_done(fake_actions, fake_sandbox):
    """flaky-clinic reads fine but answers 500 to a booking: Pippa cannot tell whether it went through."""
    at = free_times(fake_actions, fake_sandbox, provider="flaky-clinic", service="assessment")[0]
    fake_actions.run(App(), "appointments.book",
                     {"service": "physio", "provider": "Flaky Clinic", "date": DAY, "time": at}, now=NOW)
    done = fake_actions.confirm()
    assert done.state == "unknown" and done.http_status == 500
    assert done.result_text.startswith('I couldn\'t confirm whether "Book an appointment" went through.')
    assert fake_sandbox.appointments() == []


def test_a_slot_taken_before_confirm_fails(fake_actions, fake_sandbox):
    at = free_times(fake_actions, fake_sandbox)[0]
    fake_actions.run(App(), "appointments.book", {**HAIRCUT, "time": at}, now=NOW)
    other = fake_sandbox.post("/v1/providers/cut-above/appointments", {
        "name": "Somebody Else", "email": "someone@example.com", "service": "haircut", "date": DAY, "time": at})
    assert other.status == 201
    done = fake_actions.confirm()
    assert done.state == "failed" and done.http_status == 409


# ── cancelling ───────────────────────────────────────────────────────────────


def test_cancel_proposes_a_cancellation_and_confirm_cancels_it(fake_actions, fake_sandbox):
    at = free_times(fake_actions, fake_sandbox)[0]
    fake_actions.run(App(), "appointments.book", {**HAIRCUT, "time": at}, now=NOW)
    reference = fake_actions.confirm().response.json()["appointment"]["reference"]
    run = fake_actions.run(App(), "appointments.cancel", {"reference": reference.lower()}, now=NOW)
    assert run.result.data == {"status": "waiting_for_confirm", "reference": reference}
    assert run.proposal.action == "cancel_appointment"
    done = fake_actions.confirm()
    assert done.result_text == f"Done: Cancel an appointment - {reference} (A Cut Above, cancelled)"


def test_cancelling_the_first_time_asks_for_the_email_only(fake_actions):
    fake_actions.mode = "none"
    run = fake_actions.run(App(), "appointments.cancel", {"reference": "CUT-7QX2M"}, now=NOW)
    assert run.status == "needs_consent" and run.consent.scopes == ("email",)


@pytest.mark.parametrize("reference", ["", "my haircut", "CUT7QX2M"])
def test_cancel_without_a_reference_says_what_to_type(fake_actions, reference):
    with pytest.raises(MissingDetail) as raised:
        fake_actions.run(App(), "appointments.cancel", {"reference": reference}, now=NOW)
    assert raised.value.user_message == "Which appointment? Give its reference, such as CUT-7QX2M."


def test_every_request_went_only_to_the_declared_host(fake_actions, fake_sandbox):
    at = free_times(fake_actions, fake_sandbox)[0]
    fake_actions.run(App(), "appointments.book", {"service": "haircut", "city": "London", "date": DAY, "time": at},
                     now=NOW)
    fake_actions.confirm()
    assert {lookup["host"] for lookup in fake_actions.lookups} == {SANDBOX_HOST}
    assert fake_actions.blocked == []
