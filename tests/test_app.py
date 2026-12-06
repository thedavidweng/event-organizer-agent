import asyncio
import base64
import json
import tempfile
import threading
import time
import unittest
from contextlib import ExitStack
from datetime import datetime, timedelta, timezone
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
        patch("app.store_plan"),
    ]


class AppTests(unittest.TestCase):
    def setUp(self):
        token_patch = patch.dict(app.os.environ, {"BLOB_READ_WRITE_TOKEN": ""})
        token_patch.start()
        self.addCleanup(token_patch.stop)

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

    def test_plan_rate_limit_covers_plan_and_plain_message_routes_by_forwarded_ip(self):
        plan_payload = {"city": "Vancouver", "theme": "AI agents", "companies": "Cognition", "attendees": 120}
        plan = {"id": "plan-1", "input": plan_payload}

        class PlanRequest:
            headers = {"X-Forwarded-For": "203.0.113.5, 10.0.0.2"}
            client = SimpleNamespace(host="192.0.2.1")

            async def json(self):
                return plan_payload

        class MessageRequest:
            headers = {"X-Forwarded-For": "203.0.113.5, 192.0.2.3"}
            client = SimpleNamespace(host="192.0.2.2")

            async def body(self):
                return b'{"text":"Vancouver / AI agents / Cognition"}'

        with patch.dict(app.os.environ, {"TRUST_PROXY": "1", "VERCEL": ""}):
            with patch.object(app, "_PLAN_REQUESTS_BY_IP", {}):
                with patch("app.create_plan", return_value=plan) as create_plan:
                    for _ in range(app.PLAN_RATE_LIMIT):
                        response = asyncio.run(app.api_plan(PlanRequest()))
                        self.assertEqual(response.status_code, 200)
                    limited = asyncio.run(app.api_message(MessageRequest()))

        self.assertEqual(limited.status_code, 429)
        self.assertIn("wait a few minutes", json.loads(limited.body)["error"])
        self.assertEqual(create_plan.call_count, app.PLAN_RATE_LIMIT)

    def test_rate_limit_uses_platform_ip_and_ignores_untrusted_forwarded_for(self):
        request = SimpleNamespace(
            headers={
                "X-Forwarded-For": "203.0.113.99",
                "x-vercel-forwarded-for": "198.51.100.8",
            },
            client=SimpleNamespace(host="192.0.2.8"),
        )
        with patch.dict(app.os.environ, {"VERCEL": "1", "TRUST_PROXY": ""}):
            with patch.object(app, "_PLAN_REQUESTS_BY_IP", {}) as requests_by_ip:
                self.assertTrue(app.allow_plan_request(request))
                self.assertIn("198.51.100.8", requests_by_ip)

        request.headers.pop("x-vercel-forwarded-for")
        with patch.dict(app.os.environ, {"VERCEL": "", "TRUST_PROXY": "0"}):
            with patch.object(app, "_PLAN_REQUESTS_BY_IP", {}) as requests_by_ip:
                self.assertTrue(app.allow_plan_request(request))
                self.assertIn("192.0.2.8", requests_by_ip)

    def test_plan_store_uses_atomic_replace(self):
        with tempfile.TemporaryDirectory() as directory:
            plans_file = Path(directory) / "plans.json"
            plan = {"id": "plan-1"}
            original_replace = app.os.replace
            with patch.object(app, "PLANS_FILE", plans_file):
                with patch("app.os.replace", wraps=original_replace) as replace:
                    app.store_plan(plan)

            self.assertEqual(json.loads(plans_file.read_text()), {"plan-1": {**plan, "revision": 1}})
            replace.assert_called_once_with(plans_file.with_suffix(".tmp"), plans_file)

    def test_blob_put_encodes_unicode_plan_as_utf8(self):
        with tempfile.TemporaryDirectory() as directory:
            plans_file = Path(directory) / "plans.json"
            plan = {"id": "plan-unicode", "body": "approved — ready to send 中文"}
            response = SimpleNamespace(raise_for_status=lambda: None)
            with patch.object(app, "PLANS_FILE", plans_file):
                with patch.dict(app.os.environ, {"BLOB_READ_WRITE_TOKEN": "test-blob-token"}):
                    with patch.object(app.requests, "put", return_value=response) as put:
                        app.store_plan(plan)

            body = put.call_args.kwargs["data"]
            self.assertIsInstance(body, bytes)
            self.assertEqual(body.decode("utf-8"), json.dumps({**plan, "revision": 1}, ensure_ascii=False))

    def test_blob_loads_plan_after_local_file_is_cleared(self):
        with tempfile.TemporaryDirectory() as directory:
            plans_file = Path(directory) / "plans.json"
            blob_data = {}

            def response(payload):
                return SimpleNamespace(raise_for_status=lambda: None, json=lambda: payload)

            def put_blob(url, params, data, headers, timeout):
                blob_data[params["pathname"]] = data
                return response({"pathname": params["pathname"]})

            def get_blob(url, params, headers, timeout):
                if url == app.BLOB_API_URL:
                    pathname = params["prefix"]
                    blobs = (
                        [{"pathname": pathname, "url": f"https://blob.example/{pathname}"}]
                        if pathname in blob_data
                        else []
                    )
                    return response({"blobs": blobs})
                self.assertIn("cacheBust", params)
                pathname = url.removeprefix("https://blob.example/")
                return response(json.loads(blob_data[pathname]))

            plan = {"id": "plan-blob", "edit_token": "one-time-token", "audit": []}
            stored_plan = {
                "id": "plan-blob",
                "edit_token_hash": app.hashlib.sha256(b"one-time-token").hexdigest(),
                "audit": [],
                "revision": 1,
            }
            with patch.object(app, "PLANS_FILE", plans_file):
                with patch.dict(app.os.environ, {"BLOB_READ_WRITE_TOKEN": "test-blob-token"}):
                    with patch.object(app.requests, "put", side_effect=put_blob) as put:
                        with patch.object(app.requests, "get", side_effect=get_blob):
                            app.store_plan(plan)
                            headers = put.call_args.kwargs["headers"]
                            self.assertEqual(put.call_args.kwargs["params"], {"pathname": "plans/plan-blob.json"})
                            self.assertEqual(headers["x-add-random-suffix"], "0")
                            self.assertEqual(headers["x-allow-overwrite"], "1")
                            self.assertEqual(headers["x-cache-control-max-age"], "60")
                            self.assertEqual(headers["x-content-type"], "application/json")
                            blob_plan = json.loads(blob_data["plans/plan-blob.json"])
                            self.assertNotIn("edit_token", blob_plan)
                            self.assertEqual(blob_plan["edit_token_hash"], stored_plan["edit_token_hash"])
                            plans_file.unlink()
                            loaded = app.load_plan("plan-blob")

        self.assertEqual(loaded, stored_plan)

    def test_blob_approved_plan_replaces_stale_local_copy_and_gets_served(self):
        with tempfile.TemporaryDirectory() as directory:
            plans_file = Path(directory) / "plans.json"
            plan_id = "plan-stale"
            pathname = f"plans/{plan_id}.json"
            local_plan = {
                "id": plan_id,
                "revision": 1,
                "approvals": [{"id": "draft-1", "status": "pending"}],
                "audit": [],
            }
            approved_plan = {
                "id": plan_id,
                "revision": 2,
                "edit_token_hash": "stored-hash",
                "approvals": [{"id": "draft-1", "status": "approved — ready to send"}],
                "audit": [{"action": "approved"}],
            }
            plans_file.write_text(json.dumps({plan_id: local_plan}))

            def response(payload):
                return SimpleNamespace(raise_for_status=lambda: None, json=lambda: payload)

            def get_blob(url, params, headers, timeout):
                if url == app.BLOB_API_URL:
                    self.assertEqual(params, {"prefix": pathname})
                    return response({"blobs": [{"pathname": pathname, "url": f"https://blob.example/{pathname}"}]})
                self.assertIn("cacheBust", params)
                return response(approved_plan)

            class Request:
                path_params = {"plan_id": plan_id}

            with patch.object(app, "PLANS_FILE", plans_file):
                with patch.dict(app.os.environ, {"BLOB_READ_WRITE_TOKEN": "test-blob-token"}):
                    with patch.object(app.requests, "get", side_effect=get_blob):
                        loaded = app.load_plan(plan_id)
                        public_response = asyncio.run(app.api_get_plan(Request()))

            self.assertEqual(loaded["approvals"][0]["status"], "approved — ready to send")
            self.assertEqual(json.loads(plans_file.read_text())[plan_id], approved_plan)
            public_plan = json.loads(public_response.body)
            self.assertEqual(public_plan["approvals"][0]["status"], "approved — ready to send")
            self.assertNotIn("edit_token_hash", public_plan)

    def test_newer_local_revision_wins_without_blob_refresh(self):
        with tempfile.TemporaryDirectory() as directory:
            plans_file = Path(directory) / "plans.json"
            plan_id = "plan-newer-local"
            pathname = f"plans/{plan_id}.json"
            local_plan = {"id": plan_id, "revision": 2, "approvals": [{"status": "approved"}]}
            blob_plan = {"id": plan_id, "revision": 1, "approvals": [{"status": "pending"}]}
            plans_file.write_text(json.dumps({plan_id: local_plan}))

            def response(payload):
                return SimpleNamespace(raise_for_status=lambda: None, json=lambda: payload)

            def get_blob(url, params, headers, timeout):
                if url == app.BLOB_API_URL:
                    return response({"blobs": [{"pathname": pathname, "url": f"https://blob.example/{pathname}"}]})
                return response(blob_plan)

            with patch.object(app, "PLANS_FILE", plans_file):
                with patch.dict(app.os.environ, {"BLOB_READ_WRITE_TOKEN": "test-blob-token"}):
                    with patch.object(app.requests, "get", side_effect=get_blob):
                        loaded = app.load_plan(plan_id)

            self.assertEqual(loaded, local_plan)
            self.assertEqual(json.loads(plans_file.read_text())[plan_id], local_plan)

    def test_plan_get_and_decision_load_run_in_threadpool(self):
        main_thread = threading.current_thread()
        operation_threads = []
        edit_token = "threadpool-token"
        plan = {
            "id": "plan-threadpool",
            "edit_token_hash": app.hashlib.sha256(edit_token.encode()).hexdigest(),
            "approvals": [{"id": "draft-1", "body": "Draft", "title": "Outreach"}],
            "audit": [],
        }

        def load_plan(plan_id):
            operation_threads.append(threading.current_thread())
            return plan

        def store_plan(updated_plan):
            operation_threads.append(threading.current_thread())

        class GetRequest:
            path_params = {"plan_id": "plan-threadpool"}

        class DecisionRequest:
            headers = {}

            async def json(self):
                return {
                    "plan_id": "plan-threadpool",
                    "item_id": "draft-1",
                    "decision": "approved",
                    "edit_token": edit_token,
                }

        with patch.object(app, "load_plan", side_effect=load_plan):
            with patch.object(app, "store_plan", side_effect=store_plan):
                get_response = asyncio.run(app.api_get_plan(GetRequest()))
                decision_response = asyncio.run(app.api_decision(DecisionRequest()))

        self.assertEqual(get_response.status_code, 200)
        self.assertEqual(decision_response.status_code, 200)
        self.assertEqual(len(operation_threads), 3)
        self.assertTrue(all(thread is not main_thread for thread in operation_threads))

    def test_approval_writes_updated_plan_to_blob(self):
        with tempfile.TemporaryDirectory() as directory:
            plans_file = Path(directory) / "plans.json"
            uploads = []
            blob_data = {}

            def response(payload):
                return SimpleNamespace(raise_for_status=lambda: None, json=lambda: payload)

            def put_blob(url, params, data, headers, timeout):
                plan_data = json.loads(data)
                uploads.append(plan_data)
                blob_data[params["pathname"]] = plan_data
                return response({})

            def get_blob(url, params, headers, timeout):
                if url == app.BLOB_API_URL:
                    pathname = params["prefix"]
                    blobs = (
                        [{"pathname": pathname, "url": f"https://blob.example/{pathname}"}]
                        if pathname in blob_data
                        else []
                    )
                    return response({"blobs": blobs})
                pathname = url.removeprefix("https://blob.example/")
                return response(blob_data[pathname])

            plan = {
                "id": "plan-approval",
                "edit_token_hash": app.hashlib.sha256(b"token-1").hexdigest(),
                "approvals": [{"id": "draft-1", "body": "Original", "title": "Outreach"}],
                "audit": [],
            }

            class Request:
                headers = {}

                async def json(self):
                    return {
                        "plan_id": "plan-approval",
                        "item_id": "draft-1",
                        "decision": "approved",
                        "edit_token": "token-1",
                    }

            with patch.object(app, "PLANS_FILE", plans_file):
                with patch.dict(app.os.environ, {"BLOB_READ_WRITE_TOKEN": "test-blob-token"}):
                    with patch.object(app.requests, "put", side_effect=put_blob):
                        with patch.object(app.requests, "get", side_effect=get_blob):
                            app.store_plan(plan)
                            uploads.clear()
                            result = asyncio.run(app.api_decision(Request()))

            self.assertEqual(result.status_code, 200)
            self.assertEqual(uploads[-1]["approvals"][0]["status"], "approved — ready to send")
            self.assertEqual(uploads[-1]["audit"][-1]["action"], "approved")
            self.assertNotIn("edit_token", uploads[-1])

    def test_blob_failure_keeps_plan_available_from_local_file(self):
        with tempfile.TemporaryDirectory() as directory:
            plans_file = Path(directory) / "plans.json"
            plan = {"id": "plan-fallback", "approvals": [], "audit": []}
            blob_miss = SimpleNamespace(raise_for_status=lambda: None, json=lambda: {"blobs": []})
            with patch.object(app, "PLANS_FILE", plans_file):
                with patch.dict(app.os.environ, {"BLOB_READ_WRITE_TOKEN": "test-blob-token"}):
                    with patch.object(app.requests, "put", side_effect=app.requests.ConnectionError("unavailable")):
                        app.store_plan(plan)
                    with patch.object(app.requests, "get", return_value=blob_miss):
                        self.assertEqual(app.load_plan("plan-fallback"), {**plan, "revision": 1})

    def test_blob_read_exception_falls_back_to_local_copy(self):
        with tempfile.TemporaryDirectory() as directory:
            plans_file = Path(directory) / "plans.json"
            plan = {"id": "plan-read-failure", "approvals": [], "audit": []}
            plans_file.write_text(json.dumps({plan["id"]: plan}))
            with patch.object(app, "PLANS_FILE", plans_file):
                with patch.dict(app.os.environ, {"BLOB_READ_WRITE_TOKEN": "test-blob-token"}):
                    with patch.object(app.requests, "get", side_effect=app.requests.ConnectionError("unavailable")):
                        self.assertEqual(app.load_plan(plan["id"]), plan)

    def test_get_plan_never_returns_edit_token_fields(self):
        with tempfile.TemporaryDirectory() as directory:
            plans_file = Path(directory) / "plans.json"
            plan = {
                "id": "plan-public",
                "edit_token": "legacy-token",
                "edit_token_hash": "stored-hash",
            }
            plans_file.write_text(json.dumps({"plan-public": plan}))

            class Request:
                path_params = {"plan_id": "plan-public"}

            with patch.object(app, "PLANS_FILE", plans_file):
                result = asyncio.run(app.api_get_plan(Request()))

        public_plan = json.loads(result.body)
        self.assertNotIn("edit_token", public_plan)
        self.assertNotIn("edit_token_hash", public_plan)

    def test_legacy_plain_token_plan_remains_approvable(self):
        with tempfile.TemporaryDirectory() as directory:
            plans_file = Path(directory) / "plans.json"
            legacy_plan = {
                "id": "legacy-plan",
                "edit_token": "legacy-token",
                "approvals": [{"id": "draft-1", "body": "Original"}],
                "audit": [],
            }
            plans_file.write_text(json.dumps({"legacy-plan": legacy_plan}))

            class Request:
                headers = {}

                async def json(self):
                    return {
                        "plan_id": "legacy-plan",
                        "item_id": "draft-1",
                        "decision": "approved",
                        "edit_token": "legacy-token",
                    }

            with patch.object(app, "PLANS_FILE", plans_file):
                result = asyncio.run(app.api_decision(Request()))
                saved = app.load_plan("legacy-plan")

        self.assertEqual(result.status_code, 200)
        self.assertNotIn("edit_token", saved)
        self.assertEqual(saved["edit_token_hash"], app.hashlib.sha256(b"legacy-token").hexdigest())
        self.assertEqual(saved["approvals"][0]["status"], "approved — ready to send")

    def test_city_aliases_match_local_event_display_names(self):
        self.assertTrue(app.event_matches_city({"city": "New York"}, "NYC"))
        self.assertTrue(app.event_matches_city({"city": "Brooklyn"}, "Manhattan"))
        self.assertTrue(app.event_matches_city({"city": "San Francisco"}, "SF"))
        self.assertTrue(app.event_matches_city({"city": "Los Angeles"}, "LA"))
        self.assertTrue(app.event_matches_city({"luma_place_name": "New York"}, "NYC"))

    def test_short_city_aliases_do_not_match_free_text_addresses(self):
        self.assertFalse(
            app.event_matches_city(
                {"city": "Paris", "address": "Rue de la Paix, Paris"},
                "LA",
            )
        )

    def test_partner_graph_filters_other_cities_before_top_ten(self):
        events = [
            {
                "name": f"Devin Meetup Rio de Janeiro {index}",
                "source": "partner calendar: Devin",
                "city": "Rio de Janeiro",
                "host_profiles": [{"name": f"Remote Host {index}"}],
            }
            for index in range(10)
        ]
        events.append(
            {
                "name": "Vancouver AI Night",
                "source": "city discovery",
                "city": "Vancouver",
                "calendar_name": "Vancouver AI",
                "host_profiles": [{"name": "Vancouver Host"}],
            }
        )

        partners = app.recommend_partners(events, [], ["Devin"], "Vancouver")
        names = {partner["name"] for partner in partners}
        devin = next(partner for partner in partners if partner["name"] == "Devin")

        self.assertIn("Devin", names)
        self.assertIn("Vancouver Host", names)
        self.assertNotIn("Remote Host 0", names)
        self.assertIn("Format evidence: Devin Meetup Rio de Janeiro 0", devin["evidence"])

    def test_decision_preserves_newlines_and_rejects_oversized_body(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(app, "PLANS_FILE", Path(directory) / "plans.json"):
                plan = {
                    "id": "plan-1",
                    "edit_token": "token-1",
                    "approvals": [{"id": "draft-1", "body": "Original", "title": "Outreach"}],
                    "audit": [],
                }
                app.store_plan(plan)

                class Request:
                    headers = {}

                    def __init__(self, payload):
                        self.payload = payload

                    async def json(self):
                        return self.payload

                body = "First line\n第二行\nThird line"
                response = asyncio.run(
                    app.api_decision(
                        Request(
                            {
                                "plan_id": "plan-1",
                                "item_id": "draft-1",
                                "decision": "edited",
                                "edit_token": "token-1",
                                "body": body,
                            }
                        )
                    )
                )
                saved_body = app.load_plan("plan-1")["approvals"][0]["body"]
                too_long = asyncio.run(
                    app.api_decision(
                        Request(
                            {
                                "plan_id": "plan-1",
                                "item_id": "draft-1",
                                "decision": "edited",
                                "edit_token": "token-1",
                                "body": "x" * 8001,
                            }
                        )
                    )
                )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(saved_body, body)
        self.assertEqual(too_long.status_code, 413)
        self.assertIn("8,000 characters", json.loads(too_long.body)["error"])

    def test_edited_draft_stays_approvable_and_approval_audits_edited_text(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            plan = {
                "id": "plan-edit",
                "edit_token": "token-123",
                "approvals": [{"id": "draft-1", "status": "pending", "body": "Original draft"}],
                "audit": [],
            }
            with patch.object(app, "PLANS_FILE", Path(temp_dir) / "plans.json"):
                app.store_plan(plan)

                class Request:
                    headers = {}

                    def __init__(self, payload):
                        self.payload = payload

                    async def json(self):
                        return self.payload

                edit = asyncio.run(
                    app.api_decision(
                        Request(
                            {
                                "plan_id": plan["id"],
                                "item_id": "draft-1",
                                "decision": "edited",
                                "body": "Edited draft — organizer’s ask remains exact ✓",
                                "edit_token": "token-123",
                            }
                        )
                    )
                )
                approved = asyncio.run(
                    app.api_decision(
                        Request(
                            {
                                "plan_id": plan["id"],
                                "item_id": "draft-1",
                                "decision": "approved",
                                "body": "Final approved draft — it’s still exact ✓",
                                "edit_token": "token-123",
                            }
                        )
                    )
                )
                saved = app.load_plan(plan["id"])

        self.assertEqual(edit.status_code, 200)
        self.assertEqual(json.loads(edit.body)["approval"]["status"], "edited")
        self.assertEqual(approved.status_code, 200)
        self.assertEqual(saved["approvals"][0]["status"], "approved — ready to send")
        self.assertEqual(saved["approvals"][0]["body"], "Final approved draft — it’s still exact ✓")
        self.assertEqual(saved["audit"][-1]["body"], "Final approved draft — it’s still exact ✓")
        self.assertIn("edited draft", saved["audit"][-1]["note"])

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

    def test_venue_shortlist_excludes_partner_history_from_other_cities(self):
        events = [
            {
                "id": "local-event",
                "name": "Vancouver Builders Night",
                "source": "city discovery",
                "city": "Vancouver",
                "venue": "Harbour Hall",
                "address": "10 Water St, Vancouver, BC",
                "guest_count": 80,
                "start_at": "2024-03-15T18:00:00Z",
            },
            {
                "id": "sf-partner-event",
                "name": "Cognition San Francisco Meetup",
                "source": "partner calendar: Cognition",
                "city": "San Francisco",
                "venue": "The Pearl",
                "address": "601 19th St, San Francisco, CA",
                "host_profiles": [{"name": "Bay Area Organizer", "handle": "bayhost"}],
                "guest_count": 500,
                "start_at": "2024-03-15T18:00:00Z",
            },
            {
                "id": "rio-partner-event",
                "name": "Devin Meetup Rio de Janeiro",
                "source": "partner calendar: Devin",
                "city": "Rio de Janeiro",
                "venue": "Rio Hub",
                "address": "Rua Example, Rio de Janeiro, Brazil",
                "host_profiles": [{"name": "Rio Community Organizer", "handle": "riohost"}],
                "guest_count": 300,
                "start_at": "2024-03-15T18:00:00Z",
            },
        ]

        venues = app.derive_venues(events, "Vancouver", 120, "AI agents", ["Cognition"])
        partners = app.recommend_partners(events, [], ["Cognition", "Devin"], "Vancouver")
        visible_events = app.select_comparable_events(events, ["Cognition", "Devin"], city="Vancouver")
        format_history = app.select_partner_format_history(events, ["Cognition", "Devin"], "Vancouver")

        self.assertTrue(venues)
        self.assertFalse(any("San Francisco" in venue.get("address", "") for venue in venues))
        self.assertFalse(any(venue.get("name") == "The Pearl" for venue in venues))
        self.assertEqual([partner["name"] for partner in partners[:2]], ["Cognition", "Devin"])
        self.assertEqual(
            [partner["name"] for partner in partners[2:]],
            ["BC Tech Association", "Launch Academy", "SFU VentureLabs"],
        )
        self.assertTrue(
            any("Format evidence: Cognition San Francisco Meetup" in item for item in partners[0]["evidence"])
        )
        self.assertTrue(any("Format evidence: Devin Meetup Rio de Janeiro" in item for item in partners[1]["evidence"]))
        self.assertNotIn("Bay Area Organizer", [partner["name"] for partner in partners])
        self.assertNotIn("Rio Community Organizer", [partner["name"] for partner in partners])
        self.assertEqual([event["id"] for event in visible_events], ["local-event"])
        self.assertEqual(
            [event["name"] for event in format_history],
            ["Cognition San Francisco Meetup", "Devin Meetup Rio de Janeiro"],
        )

    def test_future_events_do_not_count_as_observed_attendance(self):
        future_start = (datetime.now(timezone.utc) + timedelta(days=30)).isoformat()
        venues = app.derive_venues(
            [
                {
                    "id": "future-event",
                    "name": "Upcoming Builders Night",
                    "source": "city discovery",
                    "city": "Vancouver",
                    "venue": "Future Hall",
                    "address": "10 Water St, Vancouver, BC",
                    "guest_count": 500,
                    "start_at": future_start,
                }
            ],
            "Vancouver",
            120,
            "community meetup",
        )
        venue = next(item for item in venues if item["name"] == "Future Hall")

        self.assertEqual(venue["max_attendance"], 0)
        self.assertNotIn("Observed", venue["capacity"])
        self.assertTrue(any(line.startswith("upcoming: 1") for line in venue["evidence"]))

    def test_luma_city_aliases_resolve_before_api_and_static_fallback(self):
        with patch("app.api_json", return_value=(None, "place unavailable", "failed")) as api_json:
            with patch("app.http_get", return_value=SimpleNamespace(status_code=200, text="")) as http_get:
                result = app.fetch_luma_city("San Francisco")

        self.assertEqual(api_json.call_args.args[1], {"slug": "sf"})
        self.assertEqual(http_get.call_args.args[0], "https://luma.com/sf")
        self.assertEqual(result["url"], "https://luma.com/sf")

    def test_luma_city_urls_extract_the_discovery_slug(self):
        for city_input in ("https://luma.com/vancouver?ref=example", "lu.ma/vancouver/"):
            with self.subTest(city_input=city_input):
                with patch("app.api_json", return_value=(None, "place unavailable", "failed")) as api_json:
                    with patch("app.http_get", return_value=SimpleNamespace(status_code=200, text="")) as http_get:
                        result = app.fetch_luma_city(city_input)

                self.assertEqual(api_json.call_args.args[1], {"slug": "vancouver"})
                self.assertEqual(http_get.call_args.args[0], "https://luma.com/vancouver")
                self.assertEqual(result["url"], "https://luma.com/vancouver")

    def test_luma_url_city_is_resolved_before_local_planning(self):
        city_events = [event_payload("city-event", "Vancouver AI Night", "Harbour Hall", "10 Water St, Vancouver", "Local Host", "localhost", 90)]
        with ExitStack() as stack:
            for mocked in offline_plan_patches():
                stack.enter_context(mocked)
            stack.enter_context(
                patch(
                    "app.fetch_luma_city",
                    return_value={
                        "events": city_events,
                        "place": {"name": "Vancouver"},
                        "errors": [],
                        "url": "https://luma.com/vancouver",
                        "rungs": ["keyless discovery"],
                        "state": "live",
                    },
                )
            )
            plan = app.create_plan(
                {
                    "city": "https://luma.com/vancouver",
                    "theme": "AI agents hackathon",
                    "companies": "",
                    "attendees": 120,
                }
            )

        self.assertEqual(plan["input"]["city"], "Vancouver")
        self.assertTrue(plan["events"])
        self.assertTrue(all(app.event_matches_city(event, "Vancouver") for event in plan["events"]))
        self.assertTrue(plan["venues"])
        self.assertTrue(all(app.event_matches_city(venue, "Vancouver") for venue in plan["venues"]))
        self.assertIn("Vancouver", plan["summary"]["concept"])
        self.assertNotIn("https://luma.com", plan["summary"]["concept"])
        self.assertTrue(plan["summary"]["best_comparable"])

    def test_articles_and_count_labels_use_singular_and_sound(self):
        self.assertEqual(app.indefinite_article("AI agents hackathon"), "an")
        self.assertEqual(app.indefinite_article("hour-long workshop"), "an")
        self.assertEqual(app.indefinite_article("university showcase"), "a")
        self.assertEqual(app.count_phrase(1, "entry", "entries"), "1 entry")
        self.assertEqual(app.count_phrase(2, "entry", "entries"), "2 entries")

    def test_unicode_partner_names_remain_distinct_in_graph_and_outreach(self):
        companies = ["腾讯", "百度"]
        partners = app.recommend_partners([], [], companies, "Vancouver")
        outreach = app.make_outreach("Vancouver", "AI agents", companies, 120, [], partners)

        self.assertNotEqual(app.dedupe_key(companies[0]), app.dedupe_key(companies[1]))
        self.assertEqual([partner["name"] for partner in partners[:2]], companies)
        self.assertEqual(
            [partner["name"] for partner in partners[2:]],
            ["BC Tech Association", "Launch Academy", "SFU VentureLabs"],
        )
        self.assertIn("腾讯", outreach[0]["title"])
        self.assertIn("腾讯, 百度", outreach[0]["body"])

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

    def test_whitespace_city_and_theme_use_defaults(self):
        with ExitStack() as stack:
            for mocked in offline_plan_patches():
                stack.enter_context(mocked)
            plan = app.create_plan({"city": "  ", "theme": "\n ", "companies": "", "attendees": 120})

        self.assertEqual(plan["input"]["city"], "Vancouver")
        self.assertEqual(plan["input"]["theme"], "AI agent builder showcase")

    def test_missing_calendar_uses_fallback_and_lowers_requested_partner_confidence(self):
        with ExitStack() as stack:
            for mocked in offline_plan_patches():
                stack.enter_context(mocked)
            stack.enter_context(
                patch(
                    "app.fetch_company_calendar",
                    side_effect=lambda company: (None, ["https://api.lu.ma/url returned HTTP 404"]) if company == "Cognition" else (
                        {"api_id": "cal-devin", "name": "Devin calendar", "lookup_state": "live"},
                        [],
                    ),
                )
            )
            plan = app.create_plan(
                {"city": "Vancouver", "theme": "AI agents", "companies": "Cognition, Devin", "attendees": 120}
            )

        cognition = next(partner for partner in plan["partners"] if partner["name"] == "Cognition")
        resolution = next(item for item in plan["agent_trace"] if item["step"] == "Resolve Cognition Luma calendar")
        history = next(item for item in plan["agent_trace"] if item["step"] == "Read Cognition past calendar events")
        self.assertEqual(cognition["confidence"], "low")
        self.assertEqual(resolution["status"], "fallback")
        self.assertEqual(history["status"], "fallback")

    def test_partner_calendars_are_skipped_when_no_companies_are_entered(self):
        with ExitStack() as stack:
            for mocked in offline_plan_patches():
                stack.enter_context(mocked)
            plan = app.create_plan({"city": "Vancouver", "theme": "AI agents", "companies": "", "attendees": 120})

        self.assertEqual(plan["source_health"]["partner_calendars"], "skipped")
        skipped = next(item for item in plan["agent_trace"] if item["step"] == "Resolve partner calendars")
        self.assertEqual(skipped["status"], "skipped")

    def test_plan_copy_stays_cautious_without_local_evidence(self):
        with ExitStack() as stack:
            stack.enter_context(
                patch(
                    "app.fetch_luma_city",
                    return_value={"events": [], "errors": ["Luma unavailable"], "state": "failed", "rungs": []},
                )
            )
            stack.enter_context(patch("app.enrich_event_records", return_value=([], [])))
            stack.enter_context(patch("app.fetch_company_calendar", return_value=(None, [])))
            stack.enter_context(patch("app.collect_web_resources", return_value=([], [], {"luma": "failed"})))
            stack.enter_context(patch("app.fetch_x_resources", return_value=([], [], "failed")))
            stack.enter_context(patch("app.store_plan"))
            plan = app.create_plan(
                {"city": "Atlantis", "theme": "AI agents", "companies": "Cognition", "attendees": 120}
            )

        partner_draft, venue_draft = plan["approvals"][:2]
        self.assertIn("no local comparable events were found", plan["summary"]["concept"])
        self.assertNotIn("proven local event formats", plan["summary"]["concept"])
        self.assertNotIn("strong fit", partner_draft["body"])
        self.assertNotIn("Based on comparable Luma events", partner_draft["body"])
        self.assertIn("couldn't verify your public event footprint", partner_draft["body"])
        self.assertNotIn("the shortlisted venue", venue_draft["body"])
        self.assertIn("looking for a suitable space", venue_draft["body"])
        cognition = next(partner for partner in plan["partners"] if partner["name"] == "Cognition")
        self.assertEqual(cognition["confidence"], "low")

    def test_plan_uses_local_event_as_comparable_and_separates_partner_formats(self):
        local_event = event_payload(
            "vancouver-local",
            "Vancouver AI Builders Night",
            "Harbour Hall",
            "10 Water St, Vancouver",
            "Local Host",
            "localhost",
            70,
        )
        remote_event = event_payload(
            "devin-rio",
            "Devin Meetup Rio de Janeiro",
            "Rio Hub",
            "Rua Example, Rio de Janeiro",
            "Rio Host",
            "riohost",
            500,
        )
        remote_event["event"]["geo_address_info"]["city"] = "Rio de Janeiro"

        with ExitStack() as stack:
            stack.enter_context(
                patch(
                    "app.fetch_luma_city",
                    return_value={"events": [local_event], "errors": [], "url": "https://luma.com/vancouver", "state": "live", "rungs": []},
                )
            )
            stack.enter_context(patch("app.enrich_event_records", side_effect=lambda records: (records, [])))
            stack.enter_context(
                patch(
                    "app.fetch_company_calendar",
                    side_effect=lambda company: (
                        {"api_id": f"cal-{company}", "name": f"{company} calendar", "lookup_state": "live"},
                        [],
                    ),
                )
            )
            stack.enter_context(
                patch(
                    "app.fetch_calendar_history",
                    side_effect=lambda calendar_id: (
                        ([remote_event] if calendar_id == "cal-Devin" else []),
                        None if calendar_id == "cal-Devin" else "calendar history unavailable",
                        "live",
                    ),
                )
            )
            stack.enter_context(patch("app.collect_web_resources", return_value=([], [], {})))
            stack.enter_context(patch("app.fetch_x_resources", return_value=([], [], "failed")))
            stack.enter_context(patch("app.store_plan"))
            plan = app.create_plan(
                {"city": "Vancouver", "theme": "AI agents", "companies": "Cognition, Devin", "attendees": 120}
            )

        self.assertEqual([event["id"] for event in plan["events"]], ["vancouver-local"])
        self.assertEqual(plan["summary"]["best_comparable"]["id"], "vancouver-local")
        self.assertEqual([event["name"] for event in plan["partner_format_history"]], ["Devin Meetup Rio de Janeiro"])

    def test_approval_endpoint_records_audit_and_never_marks_sent(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            with ExitStack() as stack:
                stack.enter_context(patch.object(app, "PLANS_FILE", Path(temp_dir) / "plans.json"))
                for mocked in offline_plan_patches():
                    stack.enter_context(mocked)
                plan = app.create_plan(
                    {"city": "Vancouver", "theme": "AI agents", "companies": "Cognition, Devin", "attendees": 120}
                )
            app.store_plan(plan)

            class Request:
                def __init__(self, payload, headers=None):
                    self.payload = payload
                    self.headers = headers or {}

                async def json(self):
                    return self.payload

            decision_payload = {
                "plan_id": plan["id"],
                "item_id": plan["approvals"][0]["id"],
                "decision": "approved",
            }
            missing_token = asyncio.run(app.api_decision(Request(decision_payload)))
            wrong_token = asyncio.run(app.api_decision(Request({**decision_payload, "edit_token": "wrong"})))
            approved = asyncio.run(
                app.api_decision(
                    Request(
                        {**decision_payload, "edit_token": plan["edit_token"]}
                    )
                )
            )
            approved_body = json.loads(approved.body)
            self.assertEqual(missing_token.status_code, 401)
            self.assertEqual(wrong_token.status_code, 403)
            self.assertEqual(approved.status_code, 200)
            self.assertEqual(approved_body["approval"]["status"], "approved — ready to send")
            saved = app.load_plan(plan["id"])
            self.assertEqual(saved["audit"][-1]["action"], "approved")
            self.assertIn("no outreach was sent", saved["audit"][-1]["note"])

            class GetPlanRequest:
                path_params = {"plan_id": plan["id"]}

            public_plan = asyncio.run(app.api_get_plan(GetPlanRequest()))
            self.assertNotIn("edit_token", json.loads(public_plan.body))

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
            self.assertNotEqual(app.load_plan(plan["id"])["approvals"][0]["status"], "sent")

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
                return f"https://example.com/plan/{path_params['plan_id']}"

        plan = {
            "id": "plan-1",
            "edit_token": "organizer-token",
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
        self.assertEqual(body["plan_url"], "https://example.com/plan/plan-1")
        send_call, complete_call = post.call_args_list
        self.assertEqual(send_call.args[0], "https://onkeiki.com/api/v1/developer/messaging/messages")
        self.assertEqual(
            send_call.kwargs["json"],
            {
                "target": {"conversationId": "conversation-1"},
                "text": "Plan ready for Vancouver: AI agents. Review it here: https://example.com/plan/plan-1?t=organizer-token",
            },
        )
        self.assertEqual(send_call.kwargs["headers"]["Authorization"], "Bearer test-key")
        self.assertEqual(send_call.kwargs["headers"]["Idempotency-Key"], "event-organizer-turn-1")
        self.assertEqual(
            complete_call.args[0],
            "https://onkeiki.com/api/v1/turns/turn-1/complete",
        )
        self.assertEqual(complete_call.kwargs["json"], {"status": "completed"})

    def test_plain_message_returns_tokenized_edit_url_for_creator(self):
        class Request:
            async def body(self):
                return b'{"text":"Vancouver / AI agents / Cognition"}'

            def url_for(self, name, **path_params):
                return f"https://example.com/plan/{path_params['plan_id']}"

        plan = {
            "id": "plan-1",
            "edit_token": "organizer-token",
            "input": {"city": "Vancouver", "theme": "AI agents"},
        }
        with patch("app.allow_plan_request", return_value=True):
            with patch("app.create_plan", return_value=plan):
                response = asyncio.run(app.api_message(Request()))

        body = json.loads(response.body)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(body["plan_url"], "https://example.com/plan/plan-1")
        self.assertEqual(body["edit_url"], "https://example.com/plan/plan-1?t=organizer-token")
        self.assertIn(body["edit_url"], body["reply"])

    def test_saved_plan_page_route_serves_the_frontend(self):
        route = next(route for route in app.app.routes if getattr(route, "path", None) == "/plan/{plan_id}")
        response = asyncio.run(app.plan_page(SimpleNamespace()))

        self.assertIs(route.endpoint, app.plan_page)
        self.assertEqual(Path(response.path), app.STATIC_DIR / "index.html")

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
            patch("app.store_plan"),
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
            patch("app.store_plan"),
        ]
        with ExitStack() as stack:
            for mocked in patches:
                stack.enter_context(mocked)
            plan = app.create_plan({"city": "Vancouver", "theme": "AI agents", "companies": "ZzzNoSuchCompany12345", "attendees": 100})

        partner = next(item for item in plan["partners"] if item["name"] == "ZzzNoSuchCompany12345")
        self.assertEqual(partner["confidence"], "low")
        self.assertEqual(partner["type"], "Requested collaborator · unverified")
        self.assertIn("still unverified", plan["summary"]["concept"])
        self.assertNotIn("co-created with ZzzNoSuchCompany12345", plan["summary"]["concept"])
        self.assertTrue(any("unverified leads" in warning for warning in plan["warnings"]))
        self.assertTrue(plan["approvals"][0]["title"].startswith("Verify and ask"))
        self.assertIn("couldn't verify your public event footprint", plan["approvals"][0]["body"])

    def test_public_calendar_does_not_imply_a_confirmed_cohost(self):
        with ExitStack() as stack:
            for mocked in offline_plan_patches():
                stack.enter_context(mocked)
            stack.enter_context(
                patch(
                    "app.fetch_company_calendar",
                    side_effect=lambda company: (
                        {"api_id": "cal-cognition", "name": "Cognition calendar", "lookup_state": "live"},
                        [],
                    )
                    if company == "Cognition"
                    else (None, ["not found"]),
                )
            )
            plan = app.create_plan(
                {
                    "city": "Vancouver",
                    "theme": "AI agents",
                    "companies": "Cognition, UnknownCo",
                    "attendees": 100,
                }
            )

        concept = plan["summary"]["concept"]
        self.assertIn("Cognition has a public Luma calendar (not a confirmed co-host)", concept)
        self.assertIn("UnknownCo is still unverified", concept)
        self.assertNotIn("verified collaborator", concept)
        self.assertNotIn("co-created with", concept)
        unknown_partner = next(item for item in plan["partners"] if item["name"] == "UnknownCo")
        self.assertEqual(unknown_partner["type"], "Requested collaborator · unverified")

    def test_sparse_brief_discloses_backend_defaults(self):
        with ExitStack() as stack:
            for mocked in offline_plan_patches():
                stack.enter_context(mocked)
            plan = app.create_plan({"city": "", "theme": "", "companies": "", "attendees": ""})

        self.assertEqual(plan["input"]["city"], "Vancouver")
        self.assertEqual(plan["input"]["theme"], "AI agent builder showcase")
        self.assertEqual(plan["input"]["attendees"], 120)
        self.assertTrue(any("No city was supplied" in warning for warning in plan["warnings"]))
        self.assertTrue(any("No theme was supplied" in warning for warning in plan["warnings"]))

    def test_api_plan_accepts_companies_array(self):
        payload = {
            "city": "Vancouver",
            "theme": "AI agents hackathon",
            "companies": ["Cognition", "Devin"],
            "attendees": 120,
        }

        class Request:
            headers = {}
            client = SimpleNamespace(host="198.51.100.12")

            async def json(self):
                return payload

        with ExitStack() as stack:
            for mocked in offline_plan_patches():
                stack.enter_context(mocked)
            stack.enter_context(patch("app.allow_plan_request", return_value=True))
            response = asyncio.run(app.api_plan(Request()))

        self.assertEqual(response.status_code, 200)
        plan = json.loads(response.body)
        self.assertEqual(plan["input"]["companies"], ["Cognition", "Devin"])
        self.assertTrue(any(partner["name"] == "Cognition" for partner in plan["partners"]))
        self.assertTrue(any(partner["name"] == "Devin" for partner in plan["partners"]))

    def test_api_plan_defaults_nonnumeric_attendees_without_server_error(self):
        payload = {
            "city": "Vancouver",
            "theme": "AI agents hackathon",
            "companies": "Cognition, Devin",
            "attendees": "a crowd",
        }

        class Request:
            headers = {}
            client = SimpleNamespace(host="198.51.100.13")

            async def json(self):
                return payload

        with ExitStack() as stack:
            for mocked in offline_plan_patches():
                stack.enter_context(mocked)
            stack.enter_context(patch("app.allow_plan_request", return_value=True))
            response = asyncio.run(app.api_plan(Request()))

        self.assertEqual(response.status_code, 200)
        plan = json.loads(response.body)
        self.assertEqual(plan["input"]["attendees"], 120)
        self.assertTrue(any("was not a number; using 120" in warning for warning in plan["warnings"]))

    def test_natural_language_message_brief_extracts_city_theme_and_companies(self):
        cases = {
            "event in Vancouver for AI agents with Cognition": {"city": "Vancouver", "theme": "AI agents", "companies": "Cognition"},
            "I want to host an AI hackathon in Vancouver with Cognition": {"city": "Vancouver", "theme": "AI hackathon", "companies": "Cognition"},
            "a workshop with live demos in Seattle": {"city": "Seattle", "theme": "workshop with live demos", "companies": ""},
            "Plan an AI hackathon in Seattle.": {"city": "Seattle", "theme": "AI hackathon", "companies": ""},
            "Plan a workshop in Python in Toronto": {"city": "Toronto", "theme": "workshop in Python", "companies": ""},
            "Plan an AI hackathon in Seattle with Cognition, Devin": {"city": "Seattle", "theme": "AI hackathon", "companies": "Cognition, Devin"},
            "Plan an AI hackathon in Seattle with Center for AI Safety": {"city": "Seattle", "theme": "AI hackathon", "companies": "Center for AI Safety"},
            "Plan an AI hackathon with Cognition": {"city": "Vancouver", "theme": "AI hackathon", "companies": "Cognition"},
            "Vancouver AI hackathon, Cognition, Devin": {"city": "Vancouver", "theme": "AI hackathon", "companies": "Cognition, Devin"},
            "Toronto AI hackathon with Cognition, Devin": {"city": "Toronto", "theme": "AI hackathon", "companies": "Cognition, Devin"},
            "AI hackathon in Seattle with stripe, figma": {"city": "Seattle", "theme": "AI hackathon", "companies": "stripe, figma"},
            "Meetup in Seattle with girls in tech": {"city": "Seattle", "theme": "Meetup with girls in tech", "companies": ""},
            "Meetup in Seattle with a panel on AI": {"city": "Seattle", "theme": "Meetup with a panel on AI", "companies": ""},
            "Toronto hackathon with ai coding assistants": {"city": "Toronto", "theme": "hackathon with ai coding assistants", "companies": ""},
            "Plan a meetup in Chicago about AI": {"city": "Chicago", "theme": "meetup about AI", "companies": ""},
            "Plan an AI hackathon with stripe and figma": {"city": "Vancouver", "theme": "AI hackathon", "companies": "stripe, figma"},
            "Seattle AI, robotics and hardware meetup with Microsoft": {"city": "Seattle", "theme": "AI, robotics and hardware meetup", "companies": "Microsoft"},
            "Plan a workshop with Google about AI safety in Seattle": {"city": "Seattle", "theme": "workshop about AI safety", "companies": "Google"},
            "Plan a workshop in Python in Toronto with Cognition": {"city": "Toronto", "theme": "workshop in Python", "companies": "Cognition"},
            "Plan a workshop with Q&A in Seattle": {"city": "Seattle", "theme": "workshop with Q&A", "companies": ""},
            "Python workshop in Seattle with demos and Q&A": {"city": "Seattle", "theme": "Python workshop with demos and Q&A", "companies": ""},
            "Plan a Python workshop with demos and Q&A in Seattle": {"city": "Seattle", "theme": "Python workshop with demos and Q&A", "companies": ""},
            "Plan an AI hackathon in Seattle with women in ai": {"city": "Seattle", "theme": "AI hackathon", "companies": "women in ai"},
            "Plan a workshop in Seattle with Code With Klossy": {"city": "Seattle", "theme": "workshop", "companies": "Code With Klossy"},
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(app.parse_message_brief(text), expected)

    def test_store_plan_serializes_concurrent_writes(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(app, "PLANS_FILE", Path(directory) / "plans.json"):
                threads = [
                    threading.Thread(target=app.store_plan, args=({"id": f"plan-{index}"},))
                    for index in range(12)
                ]
                for thread in threads:
                    thread.start()
                for thread in threads:
                    thread.join()
                self.assertEqual(sum(app.load_plan(f"plan-{index}") is not None for index in range(12)), 12)

    def test_curated_vancouver_venues_rank_by_capacity_fit(self):
        venues_120 = app.derive_venues([], "Vancouver", 120, "community event")
        venues_600 = app.derive_venues([], "Vancouver", 600, "community event")

        self.assertEqual(
            [venue["name"] for venue in venues_120],
            [
                "Vancouver Public Library, Central Branch",
                "The Beaumont Studios",
                "Launch Academy",
                "SFU Harbour Centre",
                "UBC Robson Square",
                "BCIT Downtown Campus",
            ],
        )
        self.assertEqual(
            [venue["name"] for venue in venues_600],
            [
                "Science World",
                "Vancouver Convention Centre",
                "UBC Robson Square",
                "Vancouver Public Library, Central Branch",
                "SFU Harbour Centre",
                "The Beaumont Studios",
            ],
        )

    def test_evidence_backed_venues_rank_ahead_of_curated_venues(self):
        events = [
            {
                "id": "luma-venue",
                "name": "Local Builders Meetup",
                "source": "city discovery",
                "city": "Vancouver",
                "venue": "Luma Hall",
                "address": "10 Water St, Vancouver, BC",
                "guest_count": 100,
                "start_at": "2024-03-15T18:00:00Z",
            },
            {
                "id": "partner-venue",
                "name": "Cognition Vancouver Meetup",
                "source": "partner calendar: Cognition",
                "city": "Vancouver",
                "venue": "Partner Hall",
                "address": "20 Water St, Vancouver, BC",
                "guest_count": 90,
                "start_at": "2024-03-15T18:00:00Z",
            },
        ]

        venues = app.derive_venues(events, "Vancouver", 120, "community event", ["Cognition"])
        evidence_positions = [index for index, venue in enumerate(venues) if venue["source_type"] != "curated"]
        curated_positions = [index for index, venue in enumerate(venues) if venue["source_type"] == "curated"]

        self.assertTrue(evidence_positions)
        self.assertTrue(curated_positions)
        self.assertLess(max(evidence_positions), min(curated_positions))

    def test_vancouver_curated_partners_follow_eight_evidence_slots(self):
        events = [
            {
                "name": "Local Builders Night",
                "source": "city discovery",
                "city": "Vancouver",
                "calendar_name": "Vancouver Builders",
                "host_profiles": [{"name": "Local Host"}],
            }
        ]

        partners = app.recommend_partners(events, [], ["Cognition"], "Vancouver")
        curated = [partner for partner in partners if partner["confidence"] == "curated"]
        requested = [f"Requested {index}" for index in range(7)]
        limited = app.recommend_partners([], [], requested, "Vancouver")
        with_exploratory = app.recommend_partners(
            [],
            [{"kind": "partner", "url": "https://research.example.org/", "title": "Research partner"}],
            requested,
            "Vancouver",
        )
        full = app.recommend_partners([], [], [f"Requested {index}" for index in range(8)], "Vancouver")
        deduplicated = app.recommend_partners([], [], ["BC Tech Association"], "Vancouver")

        self.assertEqual([partner["name"] for partner in partners[:3]], ["Cognition", "Vancouver Builders", "Local Host"])
        self.assertEqual([partner["name"] for partner in curated], ["BC Tech Association", "Launch Academy", "SFU VentureLabs"])
        self.assertTrue(all(partner["type"] == "Vancouver ecosystem (curated)" for partner in curated))
        self.assertTrue(
            all(partner["evidence"] == ["Curated local ecosystem lead — verify fit and contacts"] for partner in curated)
        )
        self.assertEqual(len(partners), 6)
        self.assertEqual(len(limited), 10)
        self.assertEqual(sum(partner["confidence"] != "curated" for partner in full), 8)
        self.assertEqual(sum(partner["confidence"] == "curated" for partner in full), 3)
        self.assertEqual(len(full), 11)
        self.assertEqual([partner["confidence"] for partner in full[-3:]], ["curated"] * 3)
        self.assertEqual(
            [partner["name"] for partner in with_exploratory[:8]],
            requested + ["research.example.org"],
        )
        self.assertEqual([partner["confidence"] for partner in with_exploratory[-3:]], ["curated"] * 3)
        self.assertEqual(sum(partner["name"] == "BC Tech Association" for partner in deduplicated), 1)

    def test_other_cities_have_no_curated_partners_or_vancouver_runbook_step(self):
        for city in ("Toronto", "Vancouver Island"):
            with self.subTest(city=city):
                partners = app.recommend_partners([], [], [f"Requested {index}" for index in range(11)], city)
                runbook = app.build_runbook("AI agents", city, 120)

                self.assertFalse(any(partner["confidence"] == "curated" for partner in partners))
                self.assertEqual(len(partners), 8)
                self.assertFalse(any("SkyTrain" in item["action"] for item in runbook))
                self.assertFalse(any("Luma's Vancouver city calendar" in item["action"] for item in runbook))

    def test_full_canadian_vancouver_name_gets_curated_partners_and_logistics(self):
        city = "Vancouver, BC, Canada"
        partners = app.recommend_partners([], [], [], city)
        runbook = app.build_runbook("AI agents", city, 120)

        self.assertTrue(app.is_vancouver_city(city))
        self.assertTrue(app.is_vancouver_city("Vancouver, B.C., Canada"))
        self.assertTrue(any(partner["confidence"] == "curated" for partner in partners))
        self.assertTrue(any("SkyTrain" in item["action"] for item in runbook))

    def test_vancouver_wa_has_no_canadian_curated_recommendations(self):
        city = "Vancouver, WA"
        venues = app.derive_venues([], city, 120, "AI agents")
        partners = app.recommend_partners([], [], [], city)
        runbook = app.build_runbook("AI agents", city, 120)

        self.assertFalse(any(venue.get("source_type") == "curated" for venue in venues))
        self.assertFalse(any(partner["confidence"] == "curated" for partner in partners))
        self.assertFalse(any("SkyTrain" in item["action"] for item in runbook))

    def test_truncated_exploratory_partner_does_not_block_curated_domain(self):
        resources = [
            {
                "kind": "partner",
                "url": f"https://research-{index}.example.org/",
                "title": f"Research partner {index}",
            }
            for index in range(8)
        ]
        resources.append(
            {
                "kind": "partner",
                "url": "https://www.wearebctech.com/",
                "title": "BC Tech Association",
            }
        )

        partners = app.recommend_partners([], resources, [], "Vancouver")

        self.assertEqual(len(partners), 11)
        self.assertNotIn("wearebctech.com", [partner["name"] for partner in partners])
        self.assertEqual(partners[8]["name"], "BC Tech Association")
        self.assertEqual(partners[8]["confidence"], "curated")


if __name__ == "__main__":
    unittest.main()
