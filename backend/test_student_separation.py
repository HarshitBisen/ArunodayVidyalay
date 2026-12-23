import asyncio
import json
from datetime import datetime
from unittest.mock import AsyncMock, Mock

import pytest

import server


def delete_student(payload, user_type="admin"):
    async def execute():
        body = json.dumps(payload).encode() if payload is not None else b""
        headers = [(b"content-type", b"application/json")]
        if user_type:
            token = server.create_jwt_token("test-user", user_type)
            headers.append((b"cookie", f"access_token={token}".encode()))
        scope = {
            "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
            "method": "DELETE", "scheme": "http", "path": "/api/admin/students/student-1",
            "raw_path": b"/api/admin/students/student-1", "query_string": b"",
            "headers": headers, "server": ("test", 80), "client": ("test", 1234),
            "root_path": "",
        }
        messages = []

        async def receive():
            return {"type": "http.request", "body": body, "more_body": False}

        async def send(message):
            messages.append(message)

        await server.app(scope, receive, send)
        return next(message["status"] for message in messages if message["type"] == "http.response.start")

    return asyncio.run(execute())


@pytest.fixture
def database(monkeypatch):
    database = Mock()
    database.students.update_one = AsyncMock(return_value=Mock(matched_count=1))
    database.payments.update_many = AsyncMock()
    monkeypatch.setattr(server, "db", database)
    return database


def test_deactivation_saves_details_without_changing_payments(database):
    month = server.month_keys_in_current_academic_year()[-1]
    assert delete_student({"separation_month": month, "separation_reason": "  Relocation  "}) == 200
    query, update = database.students.update_one.await_args.args
    assert query == server.active_student_query({"id": "student-1"})
    assert update["$set"]["active"] is False
    assert update["$set"]["separation_month"] == month
    assert update["$set"]["separation_reason"] == "Relocation"
    assert update["$set"]["separated_at"] == update["$set"]["updated_at"]
    assert update["$set"]["fee_charge_stop_month"] == update["$set"]["separated_at"][:7]
    database.payments.update_many.assert_not_awaited()


@pytest.mark.parametrize("payload", [
    None, {}, {"separation_month": "not-a-month", "separation_reason": "Moving"},
    {"separation_month": "1900-04", "separation_reason": "Moving"},
    {"separation_month": "current", "separation_reason": "   "},
])
def test_missing_or_invalid_details_do_not_deactivate(database, payload):
    if payload and payload.get("separation_month") == "current":
        payload["separation_month"] = server.month_keys_in_current_academic_year()[-1]
    assert delete_student(payload) == 422
    database.students.update_one.assert_not_awaited()
    database.payments.update_many.assert_not_awaited()


def test_deactivation_requires_admin_and_existing_active_student(database):
    payload = {"separation_month": server.month_keys_in_current_academic_year()[-1], "separation_reason": "Moving"}
    assert delete_student(payload, None) == 401
    assert delete_student(payload, "student") == 403
    database.students.update_one.assert_not_awaited()
    database.students.update_one.return_value = Mock(matched_count=0)
    assert delete_student(payload) == 404
    database.payments.update_many.assert_not_awaited()


def test_past_months_rejected_current_and_future_allowed(monkeypatch, database):
    class FixedDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 11, 20, tzinfo=tz)

    monkeypatch.setattr(server, "datetime", FixedDateTime)
    monkeypatch.setattr(server, "verify_jwt_token", lambda token: {"user_id": "test-user", "user_type": "admin"})
    for month in ["2026-04", "2026-10", "2027-04"]:
        assert delete_student({"separation_month": month, "separation_reason": "Moving"}) == 422
    database.students.update_one.assert_not_awaited()
    for month in ["2026-11", "2027-03"]:
        assert delete_student({"separation_month": month, "separation_reason": "Moving"}) == 200
        update = database.students.update_one.await_args.args[1]["$set"]
        assert update["separation_month"] == month
        assert update["fee_charge_stop_month"] == "2026-11"
    database.payments.update_many.assert_not_awaited()


def test_separated_fee_cutoff_preserves_prior_dues_and_freezes_late_fees(monkeypatch):
    class FixedDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2027, 2, 20, tzinfo=tz)

    class Cursor:
        async def to_list(self, _limit):
            return [{"status": "success", "paid_for_month": "2026-08"}]

    monkeypatch.setattr(server, "datetime", FixedDateTime)
    monkeypatch.setattr(server, "db", type("Database", (), {
        "payments": type("Payments", (), {"find": lambda self, query, projection: Cursor()})(),
        "concessions": type("Concessions", (), {"find_one": AsyncMock(return_value=None)})(),
    })())
    student = {
        "id": "student-1", "active": False, "created_at": "2026-07-01T00:00:00+00:00",
        "academic_year": "2026-27", "class_name": "1", "new_student": "no",
        "bus_opted": "yes", "distance_school": 2, "bus_fee_start_month": "2026-07",
        "separated_at": "2026-11-10T00:00:00+00:00", "fee_charge_stop_month": "2026-11",
    }
    fee = asyncio.run(server.build_fee_breakup(student, "student-1", ["2027-03"], allow_future_months=True))
    assert fee["breakup"]["meta"]["due_months"] == ["2026-07", "2026-09", "2026-10"]
    fee = asyncio.run(server.build_fee_breakup(student, "student-1"))
    assert fee["tuition_fee"] == 3000
    assert fee["bus_fee"] == 1800
    assert fee["late_fee"] == 300
    assert fee["annual_fee"] == 1000
    assert fee["total_fee"] == 6100


def test_no_one_time_fees_when_student_joined_in_cutoff_month(monkeypatch):
    class Cursor:
        async def to_list(self, _limit):
            return []

    monkeypatch.setattr(server, "db", type("Database", (), {
        "payments": type("Payments", (), {"find": lambda self, query, projection: Cursor()})(),
        "concessions": type("Concessions", (), {"find_one": AsyncMock(return_value=None)})(),
    })())
    student = {
        "id": "student-1", "active": False, "created_at": "2026-11-01T00:00:00+00:00",
        "academic_year": "2026-27", "class_name": "6", "new_student": "yes",
        "separated_at": "2026-11-20T00:00:00+00:00", "fee_charge_stop_month": "2026-11",
    }
    fee = asyncio.run(server.build_fee_breakup(student, "student-1"))
    assert fee["total_fee"] == 0


def test_offline_payment_cannot_charge_after_cutoff(monkeypatch):
    student = {"id": "student-1", "active": False, "fee_charge_stop_month": "2026-11"}
    database = Mock()
    database.students.find_one = AsyncMock(return_value=student)
    database.payments.insert_one = AsyncMock()
    monkeypatch.setattr(server, "db", database)
    monkeypatch.setattr(server, "get_admin_doc_or_403", AsyncMock(return_value={"can_record_offline_payment": True}))
    with pytest.raises(server.HTTPException) as error:
        asyncio.run(server.mark_student_paid_offline(
            "student-1", server.OfflinePaymentRequest(receipt="cash-1", selected_months=["2026-10", "2026-11"]),
            {"user_type": "admin", "user_id": "admin-1"},
        ))
    assert error.value.status_code == 400
    database.payments.insert_one.assert_not_awaited()


@pytest.mark.parametrize("class_name", [None, "1"])
def test_payment_history_includes_previously_inactive_payments_and_student_details(monkeypatch, class_name):
    inactive_student = {"id": "student-1", "name": "Separated", "roll_number": "10", "class_name": "1"}
    payment = {"student_id": "student-1", "active": False, "paid_at": "2026-10-10"}

    class Cursor:
        def __init__(self, rows):
            self.rows = rows

        async def to_list(self, _limit):
            return self.rows

    class Students:
        def find(self, query, projection):
            if query == {"active": False}:
                return Cursor([inactive_student])
            if "class_name" in query:
                assert query == {"class_name": {"$in": ["1"]}}
            else:
                assert query == {"id": {"$in": ["student-1"]}}
            return Cursor([inactive_student])

    class Payments:
        def find(self, query, projection):
            expected_visibility = {"$or": [
                {"active": {"$ne": False}}, {"student_id": {"$in": ["student-1"]}},
            ]}
            if class_name:
                assert expected_visibility in query["$and"]
                assert {"student_id": {"$in": ["student-1"]}} in query["$and"]
            else:
                assert query == expected_visibility
            return Cursor([payment.copy()])

    monkeypatch.setattr(server, "db", type("Database", (), {"students": Students(), "payments": Payments()})())
    result = asyncio.run(server.get_all_payments(class_name, None, False, {"user_type": "admin"}))
    assert result[0]["active"] is False
    assert result[0]["student"] == inactive_student
