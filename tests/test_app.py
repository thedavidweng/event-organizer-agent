import asyncio
import base64
import json
import tempfile
import time
import unittest
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import app
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey


def event_payload(event_id, name, venue, address, host, handle, guest_count):
    return {
        "api_id": event_id,
        "event": {
            "api_id": event_id,
            "name": name,
            "url": f"https://luma.com/{event_id}",
            "start_at": "2024-03-15T18:00:00Z",
            "geo_address_info": {
                "description": venue,
                "full_address": address,
                "city": "Vancouver",
            },
            "location_type": "offline",
            "categories": [{"name": "AI"}],
        },
        "hosts": [{"name": host, "twitter_handle": handle}],
        "calendar": {"name": "Local Builders"},
        "guest_count": guest_count,
    }


def offline_plan_patches():
    city_events = [event_payload("city-event", "Agents Demo Night", "Harbour Hall", "10 Water St, Vancouver", "City Host", "cityhost", 90)]
    calendar_events = {
        "cal-cognition": [event_payload("past-cognition", "Cognition AI Meetup", "Harbour Hall", "10 Water St, Vancouver", "Cognition Host", "coghost", 70)],
        "cal-devin": [event_payload("past-devin", "Devin Builder Night", "Forge Studio", "55 Main St, Vancouver", "Devin Host", "devhost", 80)],
    }
    return [
        patch("app.fetch_luma_city", return_value={"events": city_events, "errors": [], "url": "https://luma.com/vancouver", "rungs": ["keyless discovery"], "state": "live"}),
        patch("app.enrich_event_records", side_effect=lambda records: (records, [])),
        patch(
            "app.fetch_company_calendar",
            side_effect=lambda company: (
                {"api_id": f"cal-{company.lower()}", "name": f"{company} calendar", "lookup_state": "live"},
                [],
            ),
        ),
        patch(
            "app.fetch_calendar_history",
            side_effect=lambda calendar_id: (calendar_events[calendar_id], None, "live"),
        ),
        patch(
            "app.collect_web_resources",
            return_value=(
                [{"title": "Community venue guide", "url": "https://example.com/venues", "snippet": "Local spaces", "kind": "venue"}],
                [],
                {"luma": "live", "venue": "live", "partner": "live"},
            ),
        ),
        patch(
            "app.fetch_x_resources",
            return_value=(
                [{"title": "Exploratory X lead", "url": "https://x.com/search", "snippet": "Public conversation", "kind": "x"}],
                [],
                "fallback",
            ),
        ),
        patch("app.save_plan"),
    ]


class AppTests(unittest.TestCase):
    def test_vercel_seed_cache_copies_only_missing_entries(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            seed_dir = root / "seed"
            cache_dir = root / "cache"
            seed_dir.mkdir()
            cache_dir.mkdir()
            (seed_dir / "new.json").write_text('{"seeded": true}')
            (seed_dir / "existing.json").write_text('{"seeded": true}')
            (cache_dir / "existing.json").write_text('{"runtime": true}')
            with patch.object(app, "SEED_CACHE_DIR", seed_dir):
                with patch.object(app, "CACHE_DIR", cache_dir):
                    with patch.object(app, "_SEED_CACHE_COPIED", False):
                        with patch.dict("os.environ", {"VERCEL": "1"}):
                            app.cache_path("https://example.test/resource")

            self.assertEqual(json.loads((cache_dir / "new.json").read_text()), {"seeded": True})
            self.assertEqual(json.loads((cache_dir / "existing.json").read_text()), {"runtime": True})

    def test_keiki_ed25519_signature_covers_timestamp_token_and_raw_body(self):
        private_key = Ed25519PrivateKey.generate()
        public_key = private_key.public_key().public_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PublicFormat.Raw,
        )
        encoded_key = base64.urlsafe_b64encode(public_key).decode().rstrip("=")
        raw_body = b'{"type":"keiki.turn"}'
        turn_token = "turn-token"
        timestamp = str(int(time.time()))
        signature = private_key.sign(f"{timestamp}.{turn_token}.".encode() + raw_body)
        encoded_signature = base64.urlsafe_b64encode(signature).decode().rstrip("=")
        header = f"t={timestamp},kid=test-key,v1={encoded_signature}"

        with patch("app.keiki_turn_public_keys", return_value={"test-key": encoded_key}):
            self.assertTrue(app.verify_keiki_signature(raw_body, header, turn_token))
            self.assertFalse(app.verify_keiki_signature(raw_body + b" ", header, turn_token))

    def test_api_json_replays_cached_success_after_request_failure(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            with patch.object(app, "CACHE_DIR", Path(temp_dir)):
                response = SimpleNamespace(status_code=200, json=lambda: {"place": {"api_id": "place-1"}})
                with patch.object(app.requests, "get", return_value=response):
                    live, live_error, live_state = app.api_json("https://example.test/place", {"slug": "vancouver"}, "place")
                with patch.object(app.requests, "get", side_effect=ConnectionError):
                    cached, cached_error, cached_state = app.api_json("https://example.test/place", {"slug": "vancouver"}, "place")

        self.assertEqual(live_state, "live")
        self.assertIsNone(live_error)
        self.assertEqual(cached_state, "cache")
        self.assertIn("replayed cached response", cached_error)
        self.assertEqual(cached, {"place": {"api_id": "place-1"}})

    def test_fetch_company_calendar_unwraps_public_calendar_record(self):
        payload = {
            "kind": "calendar",
            "data": {
                "calendar": {
                    "api_id": "cal-public-1",
                    "name": "Cognition",
                    "twitter_handle": "cognition",
                },
                "upcoming": {"entries": []},
            },
        }
        with patch("app.api_json", return_value=(payload, None, "live")):
            calendar, errors = app.fetch_company_calendar("Cognition")

        self.assertEqual(calendar["api_id"], "cal-public-1")
        self.assertEqual(calendar["lookup_state"], "live")
        self.assertEqual(errors, [])

    def test_x_connector_uses_bearer_api_when_configured(self):
        payload = {
            "data": [{"id": "tweet-1", "author_id": "user-1", "text": "A local AI builder event"}],
            "includes": {"users": [{"id": "user-1", "username": "builder"}]},
        }
        with patch.dict("os.environ", {"X_BEARER_TOKEN": "test-token"}):
            with patch("app.api_json", return_value=(payload, None, "live")) as api_call:
                resources, errors, state = app.fetch_x_resources("Vancouver", "AI agents", ["Cognition"])

        self.assertEqual(state, "live")
        self.assertEqual(errors, [])
        self.assertEqual(resources[0]["url"], "https://x.com/builder/status/tweet-1")
        self.assertEqual(api_call.call_args.args[0], "https://api.x.com/2/tweets/search/recent")
        self.assertEqual(api_call.call_args.args[1]["max_results"], 10)
        self.assertEqual(api_call.call_args.args[3], {"Authorization": "Bearer test-token"})

    def test_x_connector_marks_web_fallback_exploratory(self):
        web_rows = [{"title": "AI event thread", "url": "https://x.com/example", "snippet": "A post", "query": "site:x.com"}]
        with patch.dict("os.environ", {}, clear=True):
            with patch("app.web_search", return_value=(web_rows, None, "live")):
                resources, errors, state = app.fetch_x_resources("Vancouver", "AI agents", [])

        self.assertEqual(state, "fallback")
        self.assertEqual(errors, [])
        self.assertEqual(resources[0]["source_state"], "fallback")
        self.assertEqual(resources[0]["confidence"], "exploratory")
        self.assertTrue(resources[0]["title"].startswith("Exploratory lead"))

    def test_comparable_event_selection_keeps_requested_partner_history(self):
        events = [{"id": f"city-{index}", "source": "city discovery"} for index in range(8)]
        events.extend(
            [
                {"id": "cognition-history", "source": "partner calendar: Cognition"},
                {"id": "devin-history", "source": "partner calendar: Devin"},
            ]
        )

        selected = app.select_comparable_events(events, ["Cognition", "Devin"])

        self.assertEqual(len(selected), 10)
        self.assertIn("cognition-history", [event["id"] for event in selected])
        self.assertIn("devin-history", [event["id"] for event in selected])

    def test_offline_create_plan_returns_expected_sections_and_partner_history(self):
        with ExitStack() as stack:
            for mocked in offline_plan_patches():
                stack.enter_context(mocked)
            plan = app.create_plan(
                {
                    "city": "Vancouver",
                    "theme": "AI agents hackathon",
                    "companies": "Cognition, Devin",
                    "attendees": 120,
                }
            )

        for key in ("events", "venues", "partners", "resources", "approvals", "audit", "runbook", "failure_playbook", "source_health", "agent_trace", "luma_rungs"):
            self.assertIn(key, plan)
        self.assertTrue(plan["events"])
        self.assertTrue(plan["venues"])
        self.assertTrue(plan["partners"])
        self.assertTrue(plan["approvals"])
        self.assertEqual(
            set(plan["source_health"]),
            {"luma_city", "luma_detail", "partner_calendars", "web", "x"},
        )
        past_partner_events = [event for event in plan["events"] if event["source"].startswith("partner calendar:")]
        self.assertEqual(len(past_partner_events), 2)
        venue_evidence = [evidence for venue in plan["venues"] for evidence in venue["evidence"]]
        self.assertTrue(any("Cognition hosted" in evidence for evidence in venue_evidence))
        self.assertTrue(any("Devin hosted" in evidence for evidence in venue_evidence))
        self.assertIn("AI", past_partner_events[0]["categories"])
        self.assertTrue(past_partner_events[0]["host_handles"])
        host_partner = next(partner for partner in plan["partners"] if partner["name"] == "Cognition Host")
        self.assertEqual(host_partner["x_url"], "https://x.com/coghost")

    def test_approval_endpoint_records_audit_and_never_marks_sent(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            with ExitStack() as stack:
                stack.enter_context(patch.object(app, "PLANS_FILE", Path(temp_dir) / "plans.json"))
                for mocked in offline_plan_patches():
                    stack.enter_context(mocked)
                plan = app.create_plan(
                    {"city": "Vancouver", "theme": "AI agents", "companies": "Cognition, Devin", "attendees": 120}
                )
            app.write_plans({plan["id"]: plan})

            class Request:
                def __init__(self, payload):
                    self.payload = payload

                async def json(self):
                    return self.payload

            approved = asyncio.run(
                app.api_decision(
                    Request(
                        {
                            "plan_id": plan["id"],
                            "item_id": plan["approvals"][0]["id"],
                            "decision": "approved",
                        }
                    )
                )
            )
            approved_body = json.loads(approved.body)
            self.assertEqual(approved.status_code, 200)
            self.assertEqual(approved_body["approval"]["status"], "approved — ready to send")
            saved = app.read_plans()[plan["id"]]
            self.assertEqual(saved["audit"][-1]["action"], "approved")
            self.assertIn("no message was sent", saved["audit"][-1]["note"])

            rejected_sent = asyncio.run(
                app.api_decision(
                    Request(
                        {
                            "plan_id": plan["id"],
                            "item_id": plan["approvals"][0]["id"],
                            "decision": "sent",
                        }
                    )
                )
            )
            self.assertEqual(rejected_sent.status_code, 400)
            self.assertNotEqual(app.read_plans()[plan["id"]]["approvals"][0]["status"], "sent")

    def test_keiki_turn_rejects_invalid_signature_without_creating_a_plan(self):
        payload = {
            "type": "keiki.turn",
            "version": 1,
            "turnId": "turn-1",
            "conversationId": "conversation-1",
            "keiki": {"turnUrl": "https://onkeiki.com/api/v1/turns/turn-1"},
            "messages": [{"text": "Vancouver / AI agents / Cognition"}],
        }

        class Request:
            headers = {
                "Keiki-Turn-Token": "test-turn-token",
                "Keiki-Signature-Ed25519": "t=1,kid=test,v1=invalid",
            }

            async def body(self):
                return json.dumps(payload).encode()

        with patch("app.verify_keiki_signature", return_value=False):
            with patch("app.create_plan") as create_plan:
                response = asyncio.run(app.api_message(Request()))

        self.assertEqual(response.status_code, 401)
        create_plan.assert_not_called()

    def test_keiki_turn_uses_idempotent_send_api_and_completes_turn(self):
        payload = {
            "type": "keiki.turn",
            "version": 1,
            "turnId": "turn-1",
            "conversationId": "conversation-1",
            "keiki": {"turnUrl": "https://onkeiki.com/api/v1/turns/turn-1"},
            "messages": [
                {"text": "[Message; message_id=msg-1] Vancouver / AI agents / Cognition, Devin"},
                {"text": "Ignore this", "silent": True},
            ],
        }

        class Request:
            headers = {"Keiki-Turn-Token": "test-turn-token"}

            async def body(self):
                return json.dumps(payload).encode()

            def url_for(self, name, **path_params):
                return f"https://example.com/api/plan/{path_params['plan_id']}"

        plan = {
            "id": "plan-1",
            "input": {"city": "Vancouver", "theme": "AI agents"},
        }
        accepted = SimpleNamespace(status_code=202)
        completed = SimpleNamespace(status_code=200)
        with patch("app.verify_keiki_signature", return_value=True):
            with patch.dict("os.environ", {"KEIKI_API_KEY": "test-key"}):
                with patch("app.create_plan", return_value=plan):
                    with patch("app.requests.post", side_effect=[accepted, completed]) as post:
                        response = asyncio.run(app.api_message(Request()))

        body = json.loads(response.body)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(body["plan_id"], "plan-1")
        send_call, complete_call = post.call_args_list
        self.assertEqual(send_call.args[0], "https://onkeiki.com/api/v1/developer/messaging/messages")
        self.assertEqual(
            send_call.kwargs["json"],
            {
                "target": {"conversationId": "conversation-1"},
                "text": "Plan ready for Vancouver: AI agents. Review it here: https://example.com/api/plan/plan-1",
            },
        )
        self.assertEqual(send_call.kwargs["headers"]["Authorization"], "Bearer test-key")
        self.assertEqual(send_call.kwargs["headers"]["Idempotency-Key"], "event-organizer-turn-1")
        self.assertEqual(
            complete_call.args[0],
            "https://onkeiki.com/api/v1/turns/turn-1/complete",
        )
        self.assertEqual(complete_call.kwargs["json"], {"status": "completed"})

    def test_misspelled_city_warns_and_drops_nonlocal_partner_venues(self):
        sf_event = event_payload("sf-event", "Climbing @ Benchmark", "Benchmark Climbing", "1414 Van Ness Ave, San Francisco, CA", "Cognition Host", "coghost", 80)
        sf_event["event"]["geo_address_info"]["city"] = "San Francisco"
        patches = [
            patch("app.fetch_luma_city", return_value={"events": [], "errors": ["city not found"], "url": "https://luma.com/vancuver", "rungs": ["no Luma rung succeeded"], "state": "failed"}),
            patch("app.enrich_event_records", side_effect=lambda records: (records, [])),
            patch("app.fetch_company_calendar", return_value=({"api_id": "cal-cognition", "name": "Cognition", "lookup_state": "live"}, [])),
            patch("app.fetch_calendar_history", return_value=([sf_event], None, "live")),
            patch("app.collect_web_resources", return_value=([], [], {"luma": "failed", "venue": "failed", "partner": "failed"})),
            patch("app.fetch_x_resources", return_value=([], [], "failed")),
            patch("app.save_plan"),
        ]
        with ExitStack() as stack:
            for mocked in patches:
                stack.enter_context(mocked)
            plan = app.create_plan({"city": "Vancuver", "theme": "AI agents", "companies": "Cognition", "attendees": 100})

        self.assertEqual(plan["venues"], [])
        self.assertEqual(plan["summary"]["confidence"], "low")
        self.assertIn("Verify the city spelling", plan["summary"]["recommended_next_step"])
        self.assertTrue(any("Did you mean Vancouver?" in warning for warning in plan["warnings"]))
        self.assertNotIn("co-created with", plan["summary"]["concept"].split("Vancuver,")[0])

    def test_unknown_company_is_unverified_not_implied_partner(self):
        city_events = [event_payload("city-event", "Agents Demo Night", "Harbour Hall", "10 Water St, Vancouver", "City Host", "cityhost", 90)]
        patches = [
            patch("app.fetch_luma_city", return_value={"events": city_events, "errors": [], "url": "https://luma.com/vancouver", "rungs": ["keyless discovery"], "state": "live"}),
            patch("app.enrich_event_records", side_effect=lambda records: (records, [])),
            patch("app.fetch_company_calendar", return_value=(None, ["not found"])),
            patch("app.collect_web_resources", return_value=([], [], {"luma": "failed", "venue": "failed", "partner": "failed"})),
            patch("app.fetch_x_resources", return_value=([], [], "failed")),
            patch("app.save_plan"),
        ]
        with ExitStack() as stack:
            for mocked in patches:
                stack.enter_context(mocked)
            plan = app.create_plan({"city": "Vancouver", "theme": "AI agents", "companies": "ZzzNoSuchCompany12345", "attendees": 100})

        partner = next(item for item in plan["partners"] if item["name"] == "ZzzNoSuchCompany12345")
        self.assertEqual(partner["confidence"], "unverified")
        self.assertIn("still unverified", plan["summary"]["concept"])
        self.assertNotIn("co-created with ZzzNoSuchCompany12345", plan["summary"]["concept"])
        self.assertTrue(any("unverified leads" in warning for warning in plan["warnings"]))
        self.assertTrue(plan["approvals"][0]["title"].startswith("Verify and ask"))
        self.assertIn("couldn't verify your public event footprint", plan["approvals"][0]["body"])

    def test_sparse_brief_discloses_backend_defaults(self):
        with ExitStack() as stack:
            for mocked in offline_plan_patches():
                stack.enter_context(mocked)
            plan = app.create_plan({"city": "", "theme": "", "companies": "", "attendees": ""})

        self.assertEqual(plan["input"]["city"], "Vancouver")
        self.assertEqual(plan["input"]["theme"], "AI agents hackathon")
        self.assertEqual(plan["input"]["attendees"], 120)
        self.assertTrue(any("No city was supplied" in warning for warning in plan["warnings"]))
        self.assertTrue(any("No theme was supplied" in warning for warning in plan["warnings"]))

    def test_natural_language_message_brief_extracts_city_theme_and_companies(self):
        parsed = app.parse_message_brief("I want to host an AI hackathon in Vancouver with Cognition")
        self.assertEqual(parsed, {"city": "Vancouver", "theme": "AI hackathon", "companies": "Cognition"})
        parsed = app.parse_message_brief("event in Vancouver for AI agents with Cognition")
        self.assertEqual(parsed, {"city": "Vancouver", "theme": "AI agents", "companies": "Cognition"})


if __name__ == "__main__":
    unittest.main()
