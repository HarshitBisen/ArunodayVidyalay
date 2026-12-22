import asyncio
from io import BytesIO
from datetime import datetime, timezone
from unittest.mock import AsyncMock, Mock
from urllib.parse import urlencode

import pytest
from openpyxl import load_workbook

import server


class StudentCursor:
    def __init__(self, students):
        self.students = students

    def __aiter__(self):
        self.iterator = iter(self.students)
        return self

    async def __anext__(self):
        try:
            return next(self.iterator)
        except StopIteration:
            raise StopAsyncIteration


class Students:
    def __init__(self, students):
        self.students = students

    def find(self, query, projection):
        assert query["active"] == {"$ne": False}
        classes = query["class_name"]["$in"]
        return StudentCursor([
            student for student in self.students
            if student.get("active") is not False and student["class_name"] in classes
        ])


def request(params, user_type="admin"):
    async def execute():
        headers = []
        if user_type:
            token = server.create_jwt_token("test-user", user_type)
            headers.append((b"cookie", f"access_token={token}".encode()))
        scope = {
            "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
            "method": "GET", "scheme": "http", "path": "/api/admin/reports/fees",
            "raw_path": b"/api/admin/reports/fees", "query_string": urlencode(params, doseq=True).encode(),
            "headers": headers, "server": ("test", 80), "client": ("test", 1234),
            "root_path": "",
        }
        messages = []

        async def receive():
            return {"type": "http.request", "body": b"", "more_body": False}

        async def send(message):
            messages.append(message)

        await server.app(scope, receive, send)
        start = next(message for message in messages if message["type"] == "http.response.start")
        body = b"".join(message.get("body", b"") for message in messages if message["type"] == "http.response.body")
        return start["status"], dict(start["headers"]), body

    return asyncio.run(execute())


@pytest.fixture
def report_data(monkeypatch):
    students = [
        {"id": "1", "enrollment_number": "AV001", "name": "=Not a formula", "class_name": "Nursery"},
        {"id": "2", "enrollment_number": "AV002", "name": "Paid Student", "class_name": "1"},
        {"id": "3", "enrollment_number": "AV003", "name": "Other", "class_name": "2"},
        {"id": "4", "enrollment_number": "AV004", "name": "Inactive", "class_name": "1", "active": False},
    ]
    monkeypatch.setattr(server, "db", type("Database", (), {"students": Students(students)})())
    balances = {"1": 1250.5, "2": 0, "3": 0, "4": 0}
    monkeypatch.setattr(server, "build_fee_breakup", AsyncMock(side_effect=lambda student, student_id: {
        "total_fee": balances[student_id],
        "annual_fee": 0, "admission_fee": 0, "caution_money": 0,
        "concession": 0, "concession_percent": None,
        "breakup": {"meta": {"monthly_components": [
            {"month": "2026-04", "bus_fee": 250.5, "tuition_fee": 1000, "late_fee": 0},
        ]}},
    }))
    summary = AsyncMock(return_value={"total_paid": 2400.0})
    monkeypatch.setattr(server, "build_paid_fee_summary", summary)
    return summary


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        ("pending", [["Enrollment number", "Name", "Class", "Month", "Bus Fee", "Tuition Fee", "Fee pending"],
                     ["AV001", "=Not a formula", "Nursery", "2026-04", 250.5, 1000, 1250.5]]),
        ("paid", [["Enrollment number", "Name", "Class", "Fee paid"], ["AV002", "Paid Student", "1", 2400]]),
    ],
)
def test_report_filters_and_workbook(report_data, status, expected):
    code, headers, body = request({"class_name": ["Nursery", "1"], "status": status})
    assert code == 200
    assert headers[b"content-type"].startswith(b"application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    assert f"fee-{status}-report.xlsx".encode() in headers[b"content-disposition"]
    sheet = load_workbook(BytesIO(body)).active
    assert [list(row) for row in sheet.values] == expected
    if status == "pending":
        assert sheet["B2"].data_type == "s"
        report_data.assert_not_awaited()
    else:
        report_data.assert_awaited_once()


def test_empty_report_and_validation(report_data):
    code, _, body = request({"class_name": ["7"], "status": "paid"})
    assert code == 200
    assert list(load_workbook(BytesIO(body)).active.values) == [("Enrollment number", "Name", "Class", "Fee paid")]
    assert request({"class_name": [""], "status": "paid"})[0] == 400
    assert request({"status": "paid"})[0] == 400
    assert request({"class_name": ["1"], "status": "unknown"})[0] == 422


def test_report_requires_admin(report_data):
    params = {"class_name": ["1"], "status": "paid"}
    assert request(params, None)[0] == 401
    assert request(params, "student")[0] == 403


def test_pending_report_uses_actual_monthly_dues(monkeypatch):
    class FixedDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 7, 20, tzinfo=tz)

    class Cursor:
        async def to_list(self, _limit):
            return [
                {"status": "success", "paid_for_month": "2026-05"},
                {"status": "success", "paid_for_month": "2026-07",
                 "breakup": {"sum": {"tuition_fee": 1000}, "meta": {"selected_months": ["2026-07"]}}},
            ]

    student = {
        "id": "1", "enrollment_number": "AV001", "name": "Student", "class_name": "1",
        "created_at": "2026-04-01T00:00:00+00:00", "academic_year": "2026-27",
        "new_student": "no", "bus_opted": "yes", "distance_school": 2,
    }
    monkeypatch.setattr(server, "datetime", FixedDateTime)
    monkeypatch.setattr(server, "db", type("Database", (), {
        "students": Students([student]),
        "payments": type("Payments", (), {"find": lambda self, query, projection: Cursor()})(),
        "concessions": type("Concessions", (), {"find_one": AsyncMock(return_value={"percent": 10})})(),
    })())

    response = asyncio.run(server.download_fee_report("pending", ["1"], {"user_type": "admin"}))
    rows = list(load_workbook(BytesIO(response.body)).active.values)
    assert rows[1:] == [
        ("AV001", "Student", "1", "2026-04", 600, 1000, 2500),
        ("AV001", "Student", "1", "2026-06", 0, 1000, 900),
        ("AV001", "Student", "1", "2026-07", 600, 0, 650),
    ]
    assert sum(row[-1] for row in rows[1:]) == 4050


def test_pending_report_fixed_concession_and_one_time_only():
    fee = {
        "annual_fee": 1000, "admission_fee": 0, "caution_money": 0,
        "concession": 1800, "concession_percent": None,
        "breakup": {"meta": {"monthly_components": [
            {"month": "2026-04", "bus_fee": 0, "tuition_fee": 1000, "late_fee": 0},
            {"month": "2026-05", "bus_fee": 600, "tuition_fee": 1000, "late_fee": 0},
        ]}},
    }
    assert server.pending_fee_report_rows(fee) == [
        ["2026-04", 0, 1000, 200],
        ["2026-05", 600, 1000, 1600],
    ]
    fee["breakup"]["meta"]["monthly_components"] = []
    fee["concession"] = 0
    assert server.pending_fee_report_rows(fee) == [[None, 0, 0, 1000]]


def test_student_receipt_pdf_is_limited_to_its_owner(monkeypatch):
    student = {
        "id": "student-1",
        "name": "Receipt Student",
        "enrollment_number": "AV001",
        "roll_number": "1",
        "class_name": "1",
        "section": "A",
        "academic_year": "2025-26",
    }
    payment = {
        "id": "payment-1",
        "student_id": "student-1",
        "amount": 2400,
        "payment_method": "Razorpay",
        "transaction_id": "pay_test123",
        "status": "success",
        "paid_for_month": "2025-04",
        "paid_at": "2025-04-15T10:30:00+00:00",
        "breakup": {
            "sum": {"annual_fee": 1000, "tuition_fee": 1000, "bus_fee": 400},
            "subs": {},
            "meta": {"selected_months": ["2025-04"]},
        },
    }

    class Collection:
        def __init__(self, record):
            self.record = record

        async def find_one(self, query, _projection):
            if self.record and all(self.record.get(key) == value for key, value in query.items() if key != "active"):
                return self.record
            return None

    monkeypatch.setattr(
        server,
        "db",
        type("Database", (), {
            "students": Collection(student),
            "payments": Collection(payment),
        })(),
    )

    response = asyncio.run(server.download_student_payment_receipt(
        "payment-1",
        {"user_type": "student", "user_id": "student-1"},
    ))
    assert response.media_type == "application/pdf"
    assert response.headers["content-disposition"].endswith('filename="fee-receipt-payment-1.pdf"')
    assert response.body.startswith(b"%PDF-")
    assert response.body.endswith(b"%%EOF\n")

    with pytest.raises(server.HTTPException) as error:
        asyncio.run(server.download_student_payment_receipt(
            "payment-1",
            {"user_type": "student", "user_id": "student-2"},
        ))
    assert error.value.status_code == 404


def test_online_payment_months_in_breakup_clear_bus_arrears(monkeypatch):
    current_month = server.month_start(datetime.now(timezone.utc))
    selected_months = [
        month for month in server.month_keys_in_current_academic_year()
        if server.month_key_to_datetime(month) <= current_month
    ]
    first_month = server.month_key_to_datetime(selected_months[0])
    bus_month_count = sum(1 for month in selected_months if not month.endswith("-06"))
    payment = {
        "student_id": "student-1",
        "status": "success",
        "paid_for_month": selected_months[-1],
        "breakup": {
            "sum": {
                "annual_fee": 1000,
                "tuition_fee": 1000 * len(selected_months),
                "bus_fee": 600 * bus_month_count,
            },
            "subs": {},
            "meta": {"selected_months": selected_months},
        },
    }

    class Cursor:
        async def to_list(self, _limit):
            return [payment]

    class Payments:
        def find(self, _query, _projection):
            return Cursor()

    class Concessions:
        async def find_one(self, _query, _projection):
            return None

    monkeypatch.setattr(
        server,
        "db",
        type("Database", (), {"payments": Payments(), "concessions": Concessions()})(),
    )
    student = {
        "id": "student-1",
        "created_at": first_month,
        "academic_year": server.academic_year_for(current_month),
        "class_name": "1",
        "new_student": "no",
        "bus_opted": "yes",
        "distance_school": 2,
        "bus_fee_start_month": selected_months[0],
    }

    fee = asyncio.run(server.build_fee_breakup(student, "student-1"))

    assert fee["total_fee"] == 0


def test_student_quote_includes_dues_and_consecutive_unpaid_future_months(monkeypatch):
    class FixedDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 11, 20, tzinfo=tz)

    class Cursor:
        async def to_list(self, _limit):
            return [{"status": "success", "paid_for_month": "2027-01"}]

    class Payments:
        def find(self, _query, _projection):
            return Cursor()

    monkeypatch.setattr(server, "datetime", FixedDateTime)
    monkeypatch.setattr(server, "db", type("Database", (), {
        "payments": Payments(),
        "concessions": type("Concessions", (), {"find_one": AsyncMock(return_value=None)})(),
    })())
    student = {
        "id": "student-1", "created_at": "2026-11-01T00:00:00+00:00",
        "academic_year": "2026-27", "class_name": "1", "new_student": "no",
    }

    quote = asyncio.run(server.student_fee_quote(student, "student-1", ["2026-12", "2027-02"]))
    assert quote["available_future_months"] == ["2026-12", "2027-02", "2027-03"]
    assert quote["pending_fee"]["total_fee"] == 2050
    assert quote["fee"]["total_fee"] == 4050
    assert quote["fee"]["breakup"]["meta"]["selected_months"] == ["2026-11", "2026-12", "2027-02"]

    for months in (["2027-02"], ["2026-12", "2026-12"], ["2027-04"]):
        with pytest.raises(server.HTTPException) as error:
            asyncio.run(server.student_fee_quote(student, "student-1", months))
        assert error.value.status_code == 400


def test_razorpay_verification_uses_captured_order_snapshot_and_is_idempotent(monkeypatch):
    breakup = {"total": 2000, "meta": {"selected_months": ["2026-11", "2026-12"]}}
    order = {"student_id": "student-1", "amount": 200000, "breakup": breakup}
    student = {"id": "student-1"}
    payments = type("Payments", (), {})()
    payments.find_one = AsyncMock(return_value=None)
    payments.insert_one = AsyncMock()
    students = type("Students", (), {})()
    students.find_one = AsyncMock(return_value=student)
    students.update_one = AsyncMock()
    orders = type("Orders", (), {})()
    orders.find_one = AsyncMock(return_value=order)
    monkeypatch.setattr(server, "db", type("Database", (), {
        "students": students, "payments": payments, "razorpay_orders": orders,
    })())
    gateway = Mock()
    gateway.payment.fetch.return_value = {
        "order_id": "order-1", "amount": 200000, "currency": "INR", "status": "captured",
    }
    monkeypatch.setattr(server, "razorpay_client", gateway)
    request = server.RazorpayPaymentVerificationRequest(
        razorpay_payment_id="pay-1", razorpay_order_id="order-1",
        razorpay_signature="signature", amount=1,
    )
    user = {"user_type": "student", "user_id": "student-1"}

    response = asyncio.run(server.verify_razorpay_payment(request, user))
    recorded = payments.insert_one.await_args.args[0]
    assert recorded["amount"] == 2000
    assert recorded["selected_months"] == ["2026-11", "2026-12"]
    assert response["breakup"] == breakup

    payments.find_one.return_value = recorded
    repeated = asyncio.run(server.verify_razorpay_payment(request, user))
    assert repeated["payment_id"] == response["payment_id"]
    assert payments.insert_one.await_count == 1

    payments.find_one.return_value = None
    gateway.payment.fetch.return_value["status"] = "authorized"
    with pytest.raises(server.HTTPException):
        asyncio.run(server.verify_razorpay_payment(request, user))
    assert payments.insert_one.await_count == 1


def test_advance_order_can_be_created_with_no_pending_dues(monkeypatch):
    students = type("Students", (), {})()
    students.find_one = AsyncMock(return_value={"id": "student-1"})
    orders = type("Orders", (), {})()
    orders.insert_one = AsyncMock()
    monkeypatch.setattr(server, "db", type("Database", (), {
        "students": students, "razorpay_orders": orders,
    })())
    breakup = {"meta": {"selected_months": ["2027-01"]}, "total": 1000}
    quote = AsyncMock(return_value={"fee": {"total_fee": 1000, "breakup": breakup}})
    monkeypatch.setattr(server, "student_fee_quote", quote)
    gateway = Mock()
    gateway.order.create.return_value = {
        "id": "order-1", "amount": 100000, "currency": "INR",
        "receipt": "receipt-1", "status": "created",
    }
    monkeypatch.setattr(server, "razorpay_client", gateway)
    user = {"user_type": "student", "user_id": "student-1"}
    request = server.RazorpayOrderRequest(amount=1000, future_months=["2027-01"])

    response = asyncio.run(server.create_razorpay_order(request, user))
    assert response["id"] == "order-1"
    assert orders.insert_one.await_args.args[0]["breakup"] == breakup
    quote.assert_awaited_once_with({"id": "student-1"}, "student-1", ["2027-01"])

    with pytest.raises(server.HTTPException):
        asyncio.run(server.create_razorpay_order(
            server.RazorpayOrderRequest(amount=1, future_months=["2027-01"]), user
        ))
    assert gateway.order.create.call_count == 1


def test_admin_advance_months_exclude_paid_and_keep_unpaid_or_partial(monkeypatch):
    class FixedDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 11, 20, tzinfo=tz)

    payments = [
        {"status": "success", "selected_months": ["2026-12"],
         "breakup": {"sum": {"tuition_fee": 1000}}},
        {"status": "success", "paid_for_month": "2027-01",
         "breakup": {"sum": {"annual_fee": 1000}}},
        {"status": "success", "paid_for_month": "2027-02"},
        {"status": "failed", "paid_for_month": "2027-03"},
    ]

    class Cursor:
        async def to_list(self, _limit):
            return payments

    class Payments:
        def find(self, _query, _projection):
            return Cursor()

    student = {
        "id": "student-1", "created_at": "2026-11-01T00:00:00+00:00",
        "academic_year": "2026-27", "class_name": "1", "new_student": "no",
    }
    students = type("Students", (), {})()
    students.find_one = AsyncMock(return_value=student)
    monkeypatch.setattr(server, "datetime", FixedDateTime)
    monkeypatch.setattr(server, "db", type("Database", (), {
        "students": students, "payments": Payments(),
        "concessions": type("Concessions", (), {"find_one": AsyncMock(return_value=None)})(),
    })())

    response = asyncio.run(server.get_available_advance_months(
        "student-1", {"user_type": "admin", "user_id": "admin-1"}
    ))
    assert response["months"] == ["2027-01", "2027-03", "2027-04", "2027-05"]


def test_offline_payment_rejects_already_paid_future_month_even_with_other_dues(monkeypatch):
    class FixedDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 11, 20, tzinfo=tz)

    students = type("Students", (), {})()
    students.find_one = AsyncMock(return_value={"id": "student-1"})
    payments = type("Payments", (), {})()
    payments.insert_one = AsyncMock()
    monkeypatch.setattr(server, "datetime", FixedDateTime)
    monkeypatch.setattr(server, "db", type("Database", (), {"students": students, "payments": payments})())
    monkeypatch.setattr(server, "get_admin_doc_or_403", AsyncMock(return_value={"can_record_offline_payment": True}))
    monkeypatch.setattr(server, "build_fee_breakup", AsyncMock(return_value={
        "total_fee": 1000, "breakup": {"meta": {"due_months": ["2027-01"], "selected_months": ["2027-01"]}},
    }))

    with pytest.raises(server.HTTPException) as error:
        asyncio.run(server.mark_student_paid_offline(
            "student-1",
            server.OfflinePaymentRequest(receipt="cash-1", selected_months=["2026-12", "2027-01"]),
            {"user_type": "admin", "user_id": "admin-1"},
        ))
    assert error.value.status_code == 400
    payments.insert_one.assert_not_awaited()
