from fastapi import FastAPI, APIRouter, HTTPException, Depends, Response, Request, Query
from fastapi.security import HTTPBearer
from dotenv import load_dotenv
from fastapi.middleware.cors import CORSMiddleware
from motor.motor_asyncio import AsyncIOMotorClient
import os
import logging
import re
from pathlib import Path
from pydantic import BaseModel, Field, ConfigDict, EmailStr, model_validator
from typing import List, Optional, Literal
from io import BytesIO
import uuid
from datetime import datetime, timezone, timedelta
from xml.sax.saxutils import escape
import bcrypt
import jwt
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError
import razorpay
from openpyxl import Workbook
from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import Image as PDFImage, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

ROOT_DIR = Path(__file__).parent
load_dotenv(ROOT_DIR / '.env')

# MongoDB connection
mongo_url = os.environ['MONGO_URL']
client = AsyncIOMotorClient(mongo_url)
db = client[os.environ['DB_NAME']]

# JWT Secret
JWT_SECRET = os.environ.get('JWT_SECRET', 'arunoday-vidyalay-secret-key-2025')
JWT_ALGORITHM = 'HS256'
JWT_EXPIRATION_HOURS = 24
ADMIN_EMAIL = os.environ.get("ADMIN_EMAIL")
ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD")
ADMIN_NAME = os.environ.get("ADMIN_NAME", "Admin")
RAZORPAY_KEY_ID = os.environ.get("RAZORPAY_KEY_ID")
RAZORPAY_KEY_SECRET = os.environ.get("RAZORPAY_KEY_SECRET")
razorpay_client = None
if RAZORPAY_KEY_ID and RAZORPAY_KEY_SECRET:
    razorpay_client = razorpay.Client(auth=(RAZORPAY_KEY_ID, RAZORPAY_KEY_SECRET))

# Security
security = HTTPBearer()

# Create the main app without a prefix
app = FastAPI()

# Create a router with the /api prefix
api_router = APIRouter(prefix="/api")

# Models
class Student(BaseModel):
    model_config = ConfigDict(extra="ignore")
    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    enrollment_number: str
    active: bool = True
    roll_number: str
    name: str
    email: Optional[EmailStr] = None
    password_hash: str
    class_name: str
    section: str
    phone: str
    parent_name: str
    parent_phone: str
    address: str
    bus_opted: str  # yes, no
    new_student: str
    pickup_location: str 
    bus_number: Optional[str] = None
    distance_school: Optional[float] = Field(default=None, ge=0)
    bus_fee_start_month: Optional[str] = None  # YYYY-MM
    admission_month: Optional[str] = None  # YYYY-MM
    fee_cycle: str = 'm'  # monthly
    academic_year: str
    fee_status: str = "pending"  # pending, paid
    fee_amount: float = 0.0
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    updated_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))

class StudentCreate(BaseModel):
    enrollment_number: Optional[str] = None
    roll_number: str
    name: str
    email: Optional[EmailStr] = None
    password: str
    class_name: str
    section: str
    phone: str
    parent_name: str
    parent_phone: str
    address: str
    bus_opted: str  # yes, no
    new_student: str
    pickup_location: str 
    bus_number: Optional[str] = None
    distance_school: Optional[float] = Field(default=None, ge=0)
    bus_fee_start_month: Optional[str] = None  # YYYY-MM
    admission_month: Optional[str] = None  # YYYY-MM
    academic_year: str

    @model_validator(mode="after")
    def validate_bus_fields(self):
        bus_opted = str(self.bus_opted or "").strip().lower()
        pickup = str(self.pickup_location or "").strip()
        bus_number = str(self.bus_number or "").strip()
        bus_fee_start_month = str(self.bus_fee_start_month or "").strip()
        if bus_opted == "yes":
            if not pickup:
                raise ValueError("pickup_location is required when bus_opted is yes")
            if not bus_number:
                raise ValueError("bus_number is required when bus_opted is yes")
            if bus_number not in {"1", "2", "3", "4", "5", "6", "7"}:
                raise ValueError("bus_number must be one of 1, 2, 3, 4, 5, 6, 7")
            if self.distance_school is None:
                raise ValueError("distance_school is required when bus_opted is yes")
            if not bus_fee_start_month:
                raise ValueError("bus_fee_start_month is required when bus_opted is yes")
            if not re.fullmatch(r"\d{4}-\d{1,2}", bus_fee_start_month):
                raise ValueError("bus_fee_start_month must be in YYYY-MM format")
            year_text, month_text = bus_fee_start_month.split("-", 1)
            month = int(month_text)
            if month < 1 or month > 12:
                raise ValueError("bus_fee_start_month must be a valid month")
            normalized_bus_month = f"{int(year_text):04d}-{month:02d}"
            if not is_in_current_academic_year(normalized_bus_month):
                raise ValueError("bus_fee_start_month must be in current academic year (April to March)")

        normalized_admission_month = normalize_month_key(self.admission_month) if self.admission_month else None
        if normalized_admission_month:
            if not is_in_current_academic_year_to_current_month(normalized_admission_month):
                raise ValueError("admission_month must be between current academic year April and current month")
        return self

class StudentUpdate(BaseModel):
    roll_number: Optional[str] = None
    email: Optional[EmailStr] = None
    class_name: Optional[str] = None
    section: Optional[str] = None
    phone: Optional[str] = None
    parent_name: Optional[str] = None
    parent_phone: Optional[str] = None
    address: Optional[str] = None
    bus_opted: Optional[str] = None
    pickup_location: Optional[str] = None
    bus_number: Optional[str] = None
    distance_school: Optional[float] = Field(default=None, ge=0)
    bus_fee_start_month: Optional[str] = None
    admission_month: Optional[str] = None
    academic_year: Optional[str] = None

class StudentSeparationRequest(BaseModel):
    separation_month: str
    separation_reason: str

    @model_validator(mode="after")
    def validate_separation(self):
        normalized_month = normalize_month_key(self.separation_month)
        current_month = month_key(datetime.now(timezone.utc))
        if normalized_month not in month_keys_in_current_academic_year() or normalized_month < current_month:
            raise ValueError("Separation month must be between the current month and the end of the academic year")
        self.separation_month = normalized_month
        self.separation_reason = self.separation_reason.strip()
        if not self.separation_reason:
            raise ValueError("Separation reason is required")
        return self

class BusServiceOverridesRequest(BaseModel):
    overrides: dict[str, Optional[bool]] = Field(default_factory=dict)

class StudentResponse(BaseModel):
    model_config = ConfigDict(extra="ignore")
    id: str
    enrollment_number: Optional[str] = None
    active: bool = True
    roll_number: str
    name: str
    email: Optional[EmailStr] = None
    class_name: str
    section: str
    phone: str
    parent_name: str
    parent_phone: str
    address: str
    bus_opted: Optional[str] = None  # yes, no
    new_student: Optional[str] = None
    pickup_location: Optional[str] = None
    bus_number: Optional[str] = None
    distance_school: Optional[float] = None
    bus_fee_start_month: Optional[str] = None
    admission_month: Optional[str] = None
    fee_status: Optional[str] = None
    fee_amount: Optional[float] = None
    academic_year: Optional[str] = None
    created_at: str
    updated_at: str

class ConcessionUpsertRequest(BaseModel):
    percent: int = Field(..., ge=0, le=100)
    reason: Optional[str] = None

class ConcessionStatusResponse(BaseModel):
    applied: bool
    percent: Optional[int] = None
    reason: Optional[str] = None
    applied_by: Optional[dict] = None
    applied_at: Optional[str] = None
    locked: bool = False
    year: Optional[int] = None

class LoginRequest(BaseModel):
    email: EmailStr
    password: str

class LoginResponse(BaseModel):
    token: Optional[str] = None
    user_type: str
    user: dict

class PasswordChangeRequest(BaseModel):
    old_password: str
    new_password: str

class PasswordResetRequest(BaseModel):
    student_id: str
    new_password: str

class AdminCreateRequest(BaseModel):
    email: EmailStr
    name: str
    password: str = Field(..., min_length=6)

class AdminPasswordResetRequest(BaseModel):
    new_password: str = Field(..., min_length=6)

class AdminPermissionsUpdateRequest(BaseModel):
    can_manage_concession: bool
    can_record_offline_payment: bool

class AdminPublicResponse(BaseModel):
    id: str
    email: EmailStr
    name: Optional[str] = None
    is_super_admin: bool = False
    can_manage_concession: bool = False
    can_record_offline_payment: bool = False
    created_at: Optional[str] = None
    updated_at: Optional[str] = None

class FeePayment(BaseModel):
    model_config = ConfigDict(extra="ignore")
    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    student_id: str
    amount: float
    payment_method: str = "Bank of Baroda Payment Gateway"
    transaction_id: str
    status: str = "success"
    paid_for_month: Optional[str] = None  # YYYY-MM
    selected_months: Optional[List[str]] = None
    breakup: Optional[dict] = None
    paid_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    active: bool = True

class FeePaymentCreate(BaseModel):
    amount: float
    transaction_id: str

class RazorpayOrderRequest(BaseModel):
    amount: float = Field(..., gt=0)
    currency: str = "INR"
    receipt: Optional[str] = None
    future_months: List[str] = Field(default_factory=list)

class StudentFeeQuoteRequest(BaseModel):
    future_months: List[str] = Field(default_factory=list)

class RazorpayPaymentVerificationRequest(BaseModel):
    razorpay_payment_id: str
    razorpay_order_id: str
    razorpay_signature: str
    amount: float

class OfflinePaymentRequest(BaseModel):
    receipt: str
    amount: Optional[float] = None
    paid_for_month: Optional[str] = None
    selected_months: Optional[List[str]] = None
    note: Optional[str] = None

class ContactForm(BaseModel):
    name: str
    email: EmailStr
    phone: str
    message: str

# Helper functions
def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode('utf-8'), bcrypt.gensalt()).decode('utf-8')

def verify_password(password: str, hashed: str) -> bool:
    return bcrypt.checkpw(password.encode('utf-8'), hashed.encode('utf-8'))

ENROLLMENT_PREFIX = "AV"
ENROLLMENT_COUNTER_ID = "student_enrollment"

def active_student_query(extra: Optional[dict] = None) -> dict:
    query = {"active": {"$ne": False}}
    if extra:
        query.update(extra)
    return query

def active_payment_query(extra: Optional[dict] = None) -> dict:
    query = {"active": {"$ne": False}}
    if extra:
        query.update(extra)
    return query

async def get_max_enrollment_sequence() -> int:
    students = await db.students.find(
        {"enrollment_number": {"$regex": rf"^{ENROLLMENT_PREFIX}\d+$"}},
        {"_id": 0, "enrollment_number": 1},
    ).to_list(10000)

    max_sequence = 0
    for student in students:
        enrollment_number = str(student.get("enrollment_number") or "").strip().upper()
        match = re.fullmatch(rf"{ENROLLMENT_PREFIX}(\d+)", enrollment_number)
        if match:
            max_sequence = max(max_sequence, int(match.group(1)))
    return max_sequence

async def generate_enrollment_number() -> str:
    max_existing_sequence = await get_max_enrollment_sequence()
    await db.counters.update_one(
        {"_id": ENROLLMENT_COUNTER_ID},
        {"$max": {"seq": max_existing_sequence}},
        upsert=True,
    )

    for _ in range(10):
        counter = await db.counters.find_one_and_update(
            {"_id": ENROLLMENT_COUNTER_ID},
            {"$inc": {"seq": 1}},
            return_document=ReturnDocument.AFTER,
        )
        sequence = int(counter.get("seq", 0))
        enrollment_number = f"{ENROLLMENT_PREFIX}{sequence:03d}"
        existing_student = await db.students.find_one(
            {"enrollment_number": enrollment_number},
            {"_id": 1},
        )
        if not existing_student:
            return enrollment_number

    raise HTTPException(status_code=500, detail="Failed to generate unique enrollment number")

def create_jwt_token(user_id: str, user_type: str) -> str:
    payload = {
        'user_id': user_id,
        'user_type': user_type,
        'exp': datetime.now(timezone.utc) + timedelta(hours=JWT_EXPIRATION_HOURS)
    }
    return jwt.encode(payload, JWT_SECRET, algorithm=JWT_ALGORITHM)

def verify_jwt_token(token: str) -> dict:
    try:
        payload = jwt.decode(token, JWT_SECRET, algorithms=[JWT_ALGORITHM])
        return payload
    except jwt.ExpiredSignatureError:
        raise HTTPException(status_code=401, detail="Token expired")
    except jwt.InvalidTokenError:
        raise HTTPException(status_code=401, detail="Invalid token")

async def get_current_user(request: Request):
    token = request.cookies.get("access_token")
    if not token:
        raise HTTPException(status_code=401, detail="Not logged in")
    return verify_jwt_token(token)

async def get_admin_user(current_user: dict = Depends(get_current_user)):
    if current_user['user_type'] != 'admin':
        raise HTTPException(status_code=403, detail="Admin access required")
    return current_user

async def require_super_admin(current_user: dict = Depends(get_admin_user)):
    admin = await db.admins.find_one({"id": current_user["user_id"]}, {"_id": 0, "is_super_admin": 1})
    if not admin or not bool(admin.get("is_super_admin")):
        raise HTTPException(status_code=403, detail="Super admin access required")
    return current_user

async def get_admin_doc_or_403(current_user: dict) -> dict:
    admin = await db.admins.find_one(
        {"id": current_user["user_id"]},
        {"_id": 0, "id": 1, "is_super_admin": 1, "can_manage_concession": 1, "can_record_offline_payment": 1},
    )
    if not admin:
        raise HTTPException(status_code=403, detail="Admin account not found")
    return admin

def has_permission(admin: dict, permission_key: str) -> bool:
    return bool(admin.get("is_super_admin")) or bool(admin.get(permission_key))

def set_auth_cookie(response: Response, token: str) -> None:
    cookie_secure = os.environ.get("COOKIE_SECURE", "false").lower() == "true"
    cookie_samesite = os.environ.get("COOKIE_SAMESITE", "lax")
    response.set_cookie(
        key="access_token",
        value=token,
        httponly=True,
        secure=cookie_secure,
        samesite=cookie_samesite,
    )

# Initialize admin user
@app.on_event("startup")
async def startup_event():
    if not ADMIN_EMAIL or not ADMIN_PASSWORD:
        logger.warning("ADMIN_EMAIL or ADMIN_PASSWORD is missing; skipping bootstrap admin creation.")
    else:
        bootstrap_email_raw = str(ADMIN_EMAIL).strip()
        bootstrap_email = bootstrap_email_raw.lower()
        existing_admin = await db.admins.find_one(
            {"email": {"$regex": f"^{re.escape(bootstrap_email_raw)}$", "$options": "i"}},
            {"_id": 0},
        )
        if not existing_admin:
            admin_data = {
                "id": str(uuid.uuid4()),
                "email": bootstrap_email,
                "password_hash": hash_password(ADMIN_PASSWORD),
                "name": ADMIN_NAME,
                "is_super_admin": True,
                "can_manage_concession": True,
                "can_record_offline_payment": True,
                "created_at": datetime.now(timezone.utc).isoformat()
            }
            await db.admins.insert_one(admin_data)
            logger.info("Bootstrap admin user created from environment configuration.")
        else:
            # Ensure the bootstrap admin is always a super admin.
            update_fields = {}
            if existing_admin.get("email") != bootstrap_email:
                update_fields["email"] = bootstrap_email
            if not bool(existing_admin.get("is_super_admin")):
                update_fields["is_super_admin"] = True
            if not bool(existing_admin.get("can_manage_concession")):
                update_fields["can_manage_concession"] = True
            if not bool(existing_admin.get("can_record_offline_payment")):
                update_fields["can_record_offline_payment"] = True
            if update_fields:
                await db.admins.update_one(
                    {"id": existing_admin.get("id")},
                    {"$set": {**update_fields, "updated_at": datetime.now(timezone.utc).isoformat()}},
                )

    try:
        await db.students.create_index("enrollment_number", unique=True)
    except Exception as exc:
        logger.warning("Could not create unique index for enrollment_number: %s", exc)

    try:
        await db.students.create_index([("active", 1), ("id", 1)])
        await db.payments.create_index("student_id")
        await db.payments.create_index("paid_for_month")
        await db.payments.create_index("paid_at")
    except Exception as exc:
        logger.warning("Could not create one or more dashboard indexes: %s", exc)

    await db.students.update_many(
        {"active": {"$exists": False}},
        {"$set": {"active": True}},
    )

# Routes
@api_router.post("/auth/login", response_model=LoginResponse)
async def login(request: LoginRequest, response: Response):
    # Check if admin
    email_in = str(request.email).strip()
    admin = await db.admins.find_one(
        {"email": {"$regex": f"^{re.escape(email_in)}$", "$options": "i"}},
        {"_id": 0},
    )
    if admin and verify_password(request.password, admin['password_hash']):
        token = create_jwt_token(admin['id'], 'admin')
        set_auth_cookie(response, token)

        return LoginResponse(
            user_type="admin",
            user={
                'id': admin['id'],
                'email': admin.get('email') or email_in,
                'name': admin.get('name'),
                'is_super_admin': bool(admin.get('is_super_admin')),
                'can_manage_concession': bool(admin.get('can_manage_concession')),
                'can_record_offline_payment': bool(admin.get('can_record_offline_payment')),
            }
        )

    
    # Check if student
    student = await db.students.find_one(
        active_student_query({"email": {"$regex": f"^{re.escape(email_in)}$", "$options": "i"}}),
        {"_id": 0},
    )
    if student and verify_password(request.password, student['password_hash']):
        token = create_jwt_token(student['id'], 'student')
        set_auth_cookie(response, token)
        return LoginResponse(
            user_type='student',
            user={
                'id': student['id'],
                'email': student['email'],
                'name': student['name'],
                'roll_number': student['roll_number'],
                'class_name': student['class_name']
            }
        )
    
    raise HTTPException(status_code=401, detail="Invalid credentials")


@api_router.post("/auth/logout")
async def logout(response: Response):
    response.delete_cookie(
        key="access_token",
        httponly=True,
        secure=os.environ.get("COOKIE_SECURE", "false").lower() == "true",
        samesite=os.environ.get("COOKIE_SAMESITE", "lax"),
    )
    return {"message": "Logged out successfully"}

# Admin routes
@api_router.get("/admin/admins", response_model=List[AdminPublicResponse])
async def list_admins(current_user: dict = Depends(get_admin_user)):
    admins = await db.admins.find({}, {"_id": 0, "password_hash": 0}).to_list(1000)
    for a in admins:
        a["created_at"] = a["created_at"].isoformat() if isinstance(a.get("created_at"), datetime) else a.get("created_at")
        a["updated_at"] = a["updated_at"].isoformat() if isinstance(a.get("updated_at"), datetime) else a.get("updated_at")
    return admins

@api_router.post("/admin/admins", response_model=AdminPublicResponse)
async def create_admin(request: AdminCreateRequest, current_user: dict = Depends(require_super_admin)):
    email_norm = str(request.email).strip().lower()
    existing = await db.admins.find_one(
        {"email": {"$regex": f"^{re.escape(email_norm)}$", "$options": "i"}},
        {"_id": 0, "id": 1},
    )
    if existing:
        raise HTTPException(status_code=400, detail="Admin with this email already exists")

    now = datetime.now(timezone.utc).isoformat()
    admin_doc = {
        "id": str(uuid.uuid4()),
        "email": email_norm,
        "name": request.name,
        "is_super_admin": False,
        "can_manage_concession": False,
        "can_record_offline_payment": False,
        "password_hash": hash_password(request.password),
        "created_at": now,
        "updated_at": now,
    }
    await db.admins.insert_one(admin_doc)
    admin_doc.pop("password_hash", None)
    return admin_doc

@api_router.post("/admin/admins/{admin_id}/reset-password")
async def reset_admin_password(admin_id: str, request: AdminPasswordResetRequest, current_user: dict = Depends(require_super_admin)):
    admin = await db.admins.find_one({"id": admin_id}, {"_id": 0, "id": 1})
    if not admin:
        raise HTTPException(status_code=404, detail="Admin not found")

    await db.admins.update_one(
        {"id": admin_id},
        {"$set": {"password_hash": hash_password(request.new_password), "updated_at": datetime.now(timezone.utc).isoformat()}},
    )
    return {"message": "Admin password updated"}

@api_router.put("/admin/admins/{admin_id}/permissions", response_model=AdminPublicResponse)
async def update_admin_permissions(
    admin_id: str,
    request: AdminPermissionsUpdateRequest,
    current_user: dict = Depends(require_super_admin),
):
    admin = await db.admins.find_one({"id": admin_id}, {"_id": 0})
    if not admin:
        raise HTTPException(status_code=404, detail="Admin not found")
    if bool(admin.get("is_super_admin")):
        raise HTTPException(status_code=400, detail="Cannot modify permissions for super admin")

    now = datetime.now(timezone.utc).isoformat()
    await db.admins.update_one(
        {"id": admin_id},
        {
            "$set": {
                "can_manage_concession": bool(request.can_manage_concession),
                "can_record_offline_payment": bool(request.can_record_offline_payment),
                "updated_at": now,
            }
        },
    )

    updated_admin = await db.admins.find_one({"id": admin_id}, {"_id": 0, "password_hash": 0})
    if not updated_admin:
        raise HTTPException(status_code=404, detail="Admin not found")

    updated_admin["created_at"] = (
        updated_admin["created_at"].isoformat()
        if isinstance(updated_admin.get("created_at"), datetime)
        else updated_admin.get("created_at")
    )
    updated_admin["updated_at"] = (
        updated_admin["updated_at"].isoformat()
        if isinstance(updated_admin.get("updated_at"), datetime)
        else updated_admin.get("updated_at")
    )
    return updated_admin

@api_router.get("/admin/students", response_model=List[StudentResponse])
async def get_all_students(unpaid_fees: bool = False, class_name: Optional[str] = None, current_user: dict = Depends(get_admin_user)):
    current_month = month_key(datetime.now(timezone.utc))
    payments = await db.payments.find(
        active_payment_query(payment_month_match_query(current_month)),
        {"_id": 0, "student_id": 1},
    ).to_list(5000)
    paid_student_ids = {p.get("student_id") for p in payments if p.get("student_id")}

    query = active_student_query()
    # Support filtering by class name(s) passed as comma-separated values
    if class_name:
        classes = [c.strip() for c in str(class_name).split(",") if c.strip()]
        if classes:
            query["class_name"] = {"$in": classes}
    if unpaid_fees:
        if paid_student_ids:
            query["id"] = {"$nin": list(paid_student_ids)}

    students = await db.students.find(query, {"_id": 0}).to_list(1000)
    for student in students:
        student['created_at'] = student['created_at'].isoformat() if isinstance(student['created_at'], datetime) else student['created_at']
        student['updated_at'] = student['updated_at'].isoformat() if isinstance(student['updated_at'], datetime) else student['updated_at']
        if not student.get("academic_year"):
            try:
                created = student.get("created_at")
                if isinstance(created, datetime):
                    created_dt = created
                else:
                    iso_str = str(created).replace('Z', '+00:00')
                    created_dt = datetime.fromisoformat(iso_str)
            except Exception:
                created_dt = datetime.now(timezone.utc)
            student["academic_year"] = academic_year_for(created_dt)
        # Populate fee_amount from computed dues; this captures arrears correctly even when current month is paid.
        try:
            fee_info = await build_fee_breakup(student, student.get("id"))
            student["fee_amount"] = float(fee_info.get("total_fee") or 0)
            student["fee_status"] = "pending" if student["fee_amount"] > 0 else "paid"
        except Exception:
            # On error, leave fee_amount as-is or set to 0
            student["fee_amount"] = float(student.get("fee_amount") or 0)
            student["fee_status"] = "pending" if student["fee_amount"] > 0 else "paid"
    return students


@api_router.get("/admin/reports/fees")
async def download_fee_report(
    status: Literal["paid", "pending"] = Query(...),
    class_name: Optional[List[str]] = Query(None),
    current_user: dict = Depends(get_admin_user),
):
    classes = list(dict.fromkeys(name.strip() for name in (class_name or []) if name.strip()))
    if not classes:
        raise HTTPException(status_code=400, detail="Select at least one class")

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Fee report"
    if status == "pending":
        sheet.append(["Enrollment number", "Name", "Class", "Month", "Bus Fee", "Tuition Fee", "Fee pending"])
    else:
        sheet.append(["Enrollment number", "Name", "Class", "Fee paid"])

    students = db.students.find(active_student_query({"class_name": {"$in": classes}}), {"_id": 0})
    async for student in students:
        fee = await build_fee_breakup(student, student["id"])
        pending = float(fee["total_fee"])
        if (pending > 0) != (status == "pending"):
            continue
        student_columns = [str(student.get("enrollment_number") or ""), str(student.get("name") or ""),
                           str(student.get("class_name") or "")]
        if status == "paid":
            summary = await build_paid_fee_summary(student, student["id"])
            rows = [[float(summary["total_paid"])]]
        else:
            rows = pending_fee_report_rows(fee)
        for row in rows:
            sheet.append(student_columns + row)
            for cell in sheet[sheet.max_row][:3]:
                cell.data_type = "s"

    output = BytesIO()
    workbook.save(output)
    return Response(
        content=output.getvalue(),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="fee-{status}-report.xlsx"'},
    )


def pending_fee_report_rows(fee: dict) -> list:
    components = fee["breakup"]["meta"]["monthly_components"]
    if not components:
        components = [{"month": None, "bus_fee": 0, "tuition_fee": 0, "late_fee": 0}]

    cents = lambda amount: round(float(amount) * 100)
    one_time = sum(cents(fee[key]) for key in ("annual_fee", "admission_fee", "caution_money"))
    concession = cents(fee["concession"])
    tuition_total = sum(cents(month["tuition_fee"]) for month in components)
    tuition_so_far = 0
    allocated_concession = 0
    rows = []
    for index, month in enumerate(components):
        tuition = cents(month["tuition_fee"])
        bus = cents(month["bus_fee"])
        balance = tuition + bus + cents(month["late_fee"]) + (one_time if index == 0 else 0)
        if fee["concession_percent"] and tuition_total:
            tuition_so_far += tuition
            cumulative = round(concession * tuition_so_far / tuition_total)
            deduction = cumulative - allocated_concession
        else:
            deduction = min(concession - allocated_concession, balance)
        allocated_concession += deduction
        balance -= deduction
        if balance:
            rows.append([month["month"], bus / 100, tuition / 100, balance / 100])
    return rows


@api_router.get("/admin/overview", response_model=dict)
async def get_admin_overview(current_user: dict = Depends(get_admin_user)):
    current_month = month_key(datetime.now(timezone.utc))

    total_students = await db.students.count_documents(active_student_query())

    paid_ids = await db.payments.distinct("student_id", active_payment_query(payment_month_match_query(current_month)))
    paid_ids = [student_id for student_id in paid_ids if student_id]
    paid_students = 0
    if paid_ids:
        paid_students = await db.students.count_documents(active_student_query({"id": {"$in": paid_ids}}))

    pending_students = max(total_students - paid_students, 0)

    recent_pipeline = [
        {"$match": active_payment_query()},
        {
            "$addFields": {
                "sort_paid_at": {
                    "$cond": [
                        {"$eq": [{"$type": "$paid_at"}, "date"]},
                        "$paid_at",
                        {
                            "$dateFromString": {
                                "dateString": "$paid_at",
                                "onError": datetime(1970, 1, 1, tzinfo=timezone.utc),
                                "onNull": datetime(1970, 1, 1, tzinfo=timezone.utc),
                            }
                        },
                    ]
                }
            }
        },
        {"$sort": {"sort_paid_at": -1}},
        {"$limit": 5},
        {
            "$project": {
                "_id": 0,
                "id": 1,
                "transaction_id": 1,
                "amount": 1,
                "status": 1,
                "paid_at": 1,
                "payment_method": 1,
            }
        },
    ]

    recent_payments = await db.payments.aggregate(recent_pipeline).to_list(5)
    for payment in recent_payments:
        paid_at = payment.get("paid_at")
        if isinstance(paid_at, datetime):
            payment["paid_at"] = paid_at.isoformat()

    return {
        "stats": {
            "total": total_students,
            "feePaid": paid_students,
            "feePending": pending_students,
        },
        "recentPayments": recent_payments,
    }

@api_router.post("/admin/students", response_model=StudentResponse)
async def create_student(student_data: StudentCreate, current_user: dict = Depends(get_admin_user)):

    conditions = []
    if not student_data.academic_year or not student_data.academic_year.strip():
        raise HTTPException(status_code=400, detail="Academic year is required")

    # check email only if provided
    if student_data.email not in [None, ""]:
        conditions.append({"email": student_data.email})

    # check roll number only if provided
    if student_data.roll_number not in [None, ""]:
        conditions.append({"roll_number": student_data.roll_number})

    # run query only if any field exists
    if conditions:
        existing = await db.students.find_one(
            active_student_query({"$or": conditions}),
            {"_id": 0}
        )

        if existing:
            raise HTTPException(
                status_code=400,
                detail="Email or roll number already exists"
            )

    enrollment_number = await generate_enrollment_number()
    
    student = Student(
        enrollment_number=enrollment_number,
        roll_number=student_data.roll_number,
        name=student_data.name,
        email=student_data.email,
        password_hash=hash_password(student_data.password),
        class_name=student_data.class_name,
        section=student_data.section,
        phone=student_data.phone,
        parent_name=student_data.parent_name,
        parent_phone=student_data.parent_phone,
        address=student_data.address,
        bus_opted=student_data.bus_opted,
        new_student=student_data.new_student,
        pickup_location=student_data.pickup_location,
        bus_number=(str(student_data.bus_number).strip() if student_data.bus_number is not None and str(student_data.bus_number).strip() else None),
        distance_school=student_data.distance_school,
        bus_fee_start_month=normalize_month_key(student_data.bus_fee_start_month),
        admission_month=normalize_month_key(student_data.admission_month),
        academic_year=(student_data.academic_year or academic_year_for(datetime.now(timezone.utc))),
    )
    
    doc = student.model_dump()
    doc['created_at'] = doc['created_at'].isoformat()
    doc['updated_at'] = doc['updated_at'].isoformat()
    
    await db.students.insert_one(doc)
    return StudentResponse(**doc)

@api_router.put("/admin/students/{student_id}", response_model=StudentResponse)
async def update_student(student_id: str, student_data: StudentUpdate, current_user: dict = Depends(get_admin_user)):
    student = await db.students.find_one(active_student_query({"id": student_id}), {"_id": 0})
    if not student:
        raise HTTPException(status_code=404, detail="Student not found")
    
    update_data = student_data.model_dump(exclude_unset=True)
    if "bus_number" in update_data:
        raw_bus_number = update_data.get("bus_number")
        update_data["bus_number"] = str(raw_bus_number).strip() if raw_bus_number is not None and str(raw_bus_number).strip() else None
    if "academic_year" in update_data:
        if not update_data["academic_year"] or not str(update_data["academic_year"]).strip():
            raise HTTPException(status_code=400, detail="Academic year is required")

    if "bus_fee_start_month" in update_data:
        raw_bus_month = update_data.get("bus_fee_start_month")
        if raw_bus_month in (None, ""):
            update_data["bus_fee_start_month"] = None
        else:
            normalized_bus_month = normalize_month_key(raw_bus_month)
            if not normalized_bus_month:
                raise HTTPException(status_code=400, detail="Bus fee start month must be in YYYY-MM format")
            if not is_in_current_academic_year(normalized_bus_month):
                raise HTTPException(status_code=400, detail="Bus fee start month must be in current academic year (April to March)")
            update_data["bus_fee_start_month"] = normalized_bus_month

    if "admission_month" in update_data:
        raw_admission_month = update_data.get("admission_month")
        if raw_admission_month in (None, ""):
            update_data["admission_month"] = None
        else:
            normalized_admission_month = normalize_month_key(raw_admission_month)
            if not normalized_admission_month:
                raise HTTPException(status_code=400, detail="Admission month must be in YYYY-MM format")
            if not is_in_current_academic_year_to_current_month(normalized_admission_month):
                raise HTTPException(status_code=400, detail="Admission month must be between current academic year April and current month")
            update_data["admission_month"] = normalized_admission_month

    # If bus service is opted (either already or being updated to yes), pickup location and distance are mandatory.
    merged = {**student, **update_data}
    bus_opted = str(merged.get("bus_opted") or "").strip().lower()
    if bus_opted == "yes":
        pickup = str(merged.get("pickup_location") or "").strip()
        if not pickup:
            raise HTTPException(status_code=400, detail="Pickup location is required when bus service is opted")
        bus_number = str(merged.get("bus_number") or "").strip()
        original_bus_opted = str(student.get("bus_opted") or "").strip().lower()
        legacy_bus_number_missing = original_bus_opted == "yes" and not str(student.get("bus_number") or "").strip()
        bus_status_changed = "bus_opted" in update_data and str(update_data.get("bus_opted") or "").strip().lower() != original_bus_opted
        bus_number_explicitly_updated = "bus_number" in update_data
        if not bus_number and (bus_status_changed or bus_number_explicitly_updated or not legacy_bus_number_missing):
            raise HTTPException(status_code=400, detail="Bus number is required when bus service is opted")
        if bus_number not in {"1", "2", "3", "4", "5"}:
            if bus_number:
                raise HTTPException(status_code=400, detail="Bus number must be one of 1, 2, 3, 4, 5")
        if bus_number:
            update_data["bus_number"] = bus_number
        if merged.get("distance_school") is None:
            raise HTTPException(status_code=400, detail="Distance from school is required when bus service is opted")
        bus_fee_start_month = normalize_month_key(merged.get("bus_fee_start_month"))
        if not bus_fee_start_month:
            raise HTTPException(status_code=400, detail="Bus fee start month is required when bus service is opted")
        update_data["bus_fee_start_month"] = bus_fee_start_month
    else:
        update_data["bus_number"] = None
        update_data["bus_fee_start_month"] = None
    if update_data:
        update_data['updated_at'] = datetime.now(timezone.utc).isoformat()
        await db.students.update_one(active_student_query({"id": student_id}), {"$set": update_data})
    
    updated_student = await db.students.find_one(active_student_query({"id": student_id}), {"_id": 0})
    return StudentResponse(**updated_student)

@api_router.delete("/admin/students/{student_id}")
async def deactivate_student(student_id: str, separation: StudentSeparationRequest, current_user: dict = Depends(get_admin_user)):
    now = datetime.now(timezone.utc)
    result = await db.students.update_one(
        active_student_query({"id": student_id}),
        {"$set": {
            "active": False,
            "separation_month": separation.separation_month,
            "separation_reason": separation.separation_reason,
            "separated_at": now.isoformat(),
            "fee_charge_stop_month": month_key(now),
            "updated_at": now.isoformat(),
        }},
    )
    if result.matched_count == 0:
        raise HTTPException(status_code=404, detail="Student not found")

    return {"message": "Student deactivated successfully"}

@api_router.post("/admin/students/{student_id}/reset-password")
async def reset_student_password(student_id: str, request: PasswordResetRequest, current_user: dict = Depends(get_admin_user)):
    student = await db.students.find_one(active_student_query({"id": student_id}), {"_id": 0})
    if not student:
        raise HTTPException(status_code=404, detail="Student not found")
    
    new_hash = hash_password(request.new_password)
    await db.students.update_one(
        active_student_query({"id": student_id}),
        {"$set": {"password_hash": new_hash, "updated_at": datetime.now(timezone.utc).isoformat()}}
    )
    return {"message": "Password reset successfully"}

@api_router.get("/admin/students/{student_id}/concession", response_model=ConcessionStatusResponse)
async def get_student_concession(student_id: str, current_user: dict = Depends(get_admin_user)):
    student = await db.students.find_one(active_student_query({"id": student_id}), {"_id": 0})
    if not student:
        raise HTTPException(status_code=404, detail="Student not found")

    concession = await db.concessions.find_one({"student_id": student_id}, {"_id": 0})
    if not concession or concession.get("percent") is None:
        return ConcessionStatusResponse(applied=False)

    now_year = datetime.now(timezone.utc).year
    concession_year = concession.get("year")
    return ConcessionStatusResponse(
        applied=True,
        percent=int(concession["percent"]),
        reason=concession.get("reason"),
        applied_by=concession.get("applied_by"),
        applied_at=concession.get("applied_at"),
        locked=bool(concession_year == now_year),
        year=concession_year,
    )

@api_router.get("/admin/students/{student_id}/bus-paid-months", response_model=dict)
async def get_student_bus_paid_months(student_id: str, current_user: dict = Depends(get_admin_user)):
    student = await db.students.find_one(active_student_query({"id": student_id}), {"_id": 0, "id": 1})
    if not student:
        raise HTTPException(status_code=404, detail="Student not found")

    valid_current_ay_months = set(month_keys_in_current_academic_year())
    payments = await db.payments.find(
        active_payment_query({"student_id": student_id}),
        {"_id": 0, "status": 1, "paid_for_month": 1, "selected_months": 1, "paid_at": 1, "breakup": 1},
    ).to_list(1000)

    paid_months = set()
    for payment in payments:
        if str(payment.get("status") or "success").lower() != "success":
            continue

        breakup_sum = payment_breakup_sum(payment)
        if not breakup_sum:
            continue
        if float(breakup_sum.get("bus_fee", 0) or 0) <= 0:
            continue

        for covered_month in payment_covered_months(payment):
            month_value = month_key(covered_month)
            if month_value in valid_current_ay_months:
                paid_months.add(month_value)

    return {"months": sorted(list(paid_months))}

def bus_service_months_available_for_update() -> List[str]:
    current_month = month_start(datetime.now(timezone.utc))
    return [
        value
        for value in month_keys_in_current_academic_year()
        if int(value.split("-")[1]) >= 11 and month_key_to_datetime(value) >= current_month
    ]

@api_router.get("/admin/students/{student_id}/bus-service-months", response_model=dict)
async def get_student_bus_service_months(student_id: str, current_user: dict = Depends(get_admin_user)):
    student = await db.students.find_one(active_student_query({"id": student_id}), {"_id": 0})
    if not student:
        raise HTTPException(status_code=404, detail="Student not found")
    stored_overrides = student.get("bus_service_month_overrides")
    overrides = stored_overrides if isinstance(stored_overrides, dict) else {}
    return {
        "months": bus_service_months_available_for_update(),
        "overrides": {
            key: value
            for key, value in overrides.items()
            if normalize_month_key(key) and isinstance(value, bool)
        },
    }

@api_router.put("/admin/students/{student_id}/bus-service-months", response_model=dict)
async def update_student_bus_service_months(
    student_id: str,
    request: BusServiceOverridesRequest,
    current_user: dict = Depends(get_admin_user),
):
    student = await db.students.find_one(active_student_query({"id": student_id}), {"_id": 0})
    if not student:
        raise HTTPException(status_code=404, detail="Student not found")
    if str(student.get("bus_opted") or "").strip().lower() != "yes":
        raise HTTPException(status_code=400, detail="Bus service must be opted in before setting monthly options")

    editable_months = set(bus_service_months_available_for_update())
    set_fields = {}
    unset_fields = {}
    for raw_month, opted in request.overrides.items():
        normalized_month = normalize_month_key(raw_month)
        if not normalized_month or normalized_month not in editable_months:
            raise HTTPException(status_code=400, detail="Only November onward current or future months can be changed")
        field_path = f"bus_service_month_overrides.{normalized_month}"
        if opted is None:
            unset_fields[field_path] = ""
        else:
            set_fields[field_path] = opted

    update_fields = {"updated_at": datetime.now(timezone.utc).isoformat(), **set_fields}
    update_operation = {"$set": update_fields}
    if unset_fields:
        update_operation["$unset"] = unset_fields
    await db.students.update_one(active_student_query({"id": student_id}), update_operation)
    updated_student = await db.students.find_one(active_student_query({"id": student_id}), {"_id": 0})
    stored_overrides = updated_student.get("bus_service_month_overrides") if updated_student else {}
    return {
        "months": bus_service_months_available_for_update(),
        "overrides": stored_overrides if isinstance(stored_overrides, dict) else {},
    }

@api_router.put("/admin/students/{student_id}/concession", response_model=ConcessionStatusResponse)
async def upsert_student_concession(
    student_id: str,
    payload: ConcessionUpsertRequest,
    current_user: dict = Depends(get_admin_user),
    ):
    admin_doc = await get_admin_doc_or_403(current_user)
    if not has_permission(admin_doc, "can_manage_concession"):
        raise HTTPException(status_code=403, detail="You do not have permission to apply concession")

    student = await db.students.find_one(
        active_student_query({"id": student_id}),
        {"_id": 0},
    )
    if not student:
        raise HTTPException(status_code=404, detail="Student not found")

    if payload.percent not in (25, 50, 75, 100):
        raise HTTPException(status_code=400, detail="Concession percent must be 25, 50, 75, or 100")

    reason = payload.reason.strip().lower() if isinstance(payload.reason, str) else None
    if reason not in (None, "", "sibling", "staff", "government sponsored"):
        raise HTTPException(status_code=400, detail="Invalid concession reason")

    now_year = datetime.now(timezone.utc).year
    existing_concession = await db.concessions.find_one(
        {"student_id": student_id},
        {"_id": 0},
    )
    if (
        existing_concession
        and existing_concession.get("percent") is not None
        and existing_concession.get("year") == now_year
    ):
        raise HTTPException(status_code=400, detail="Concession already applied for this year and cannot be changed")

    now = datetime.now(timezone.utc).isoformat()
    admin = await db.admins.find_one(
        {"id": current_user["user_id"]},
        {"_id": 0, "id": 1, "name": 1, "email": 1},
    )
    applied_by = None
    if admin:
        applied_by = {
            "admin_id": admin.get("id"),
            "name": admin.get("name"),
            "email": admin.get("email"),
        }

    await db.concessions.update_one(
        {"student_id": student_id},
        {
            "$set": {
                "student_id": student_id,
                "percent": int(payload.percent),
                "reason": (reason or None),
                "year": now_year,
                "applied_by": applied_by,
                "applied_at": now,
                "updated_at": now,
            },
            "$setOnInsert": {"id": str(uuid.uuid4()), "created_at": now},
        },
        upsert=True,
    )

    return ConcessionStatusResponse(
        applied=True,
        percent=int(payload.percent),
        reason=(reason or None),
        applied_by=applied_by,
        applied_at=now,
        locked=True,
        year=now_year,
    )

@api_router.delete("/admin/students/{student_id}/concession", response_model=ConcessionStatusResponse)
async def delete_student_concession(student_id: str, current_user: dict = Depends(get_admin_user)):
    admin_doc = await get_admin_doc_or_403(current_user)
    if not has_permission(admin_doc, "can_manage_concession"):
        raise HTTPException(status_code=403, detail="You do not have permission to manage concession")

    student = await db.students.find_one(active_student_query({"id": student_id}), {"_id": 0})
    if not student:
        raise HTTPException(status_code=404, detail="Student not found")

    now_year = datetime.now(timezone.utc).year
    existing_concession = await db.concessions.find_one({"student_id": student_id}, {"_id": 0})
    if existing_concession and existing_concession.get("percent") is not None and existing_concession.get("year") == now_year:
        raise HTTPException(status_code=400, detail="Concession already applied for this year and cannot be changed")

    await db.concessions.delete_one({"student_id": student_id})
    return ConcessionStatusResponse(applied=False)

@api_router.get("/admin/payments", response_model=List[dict])
async def get_all_payments(class_name: Optional[str] = None, month: Optional[str] = None, include_advance: bool = False, current_user: dict = Depends(get_admin_user)):
    # Build query parts
    query_parts = []

    # Advance payments filter: payments that cover at least one future month
    if include_advance:
        current_month_str = month_key(datetime.now(timezone.utc))
        query_parts.append({"selected_months": {"$elemMatch": {"$gt": current_month_str}}})

    # Month filter
    if month:
        months = []
        seen = set()
        for month_token in str(month).split(","):
            month_value = month_token.strip()
            if not month_value or month_value in seen:
                continue
            seen.add(month_value)
            months.append(month_value)

        if months:
            # payment_month_match_query returns an OR clause for each month
            month_or_clauses = []
            for month_value in months:
                month_query = payment_month_match_query(month_value)
                if isinstance(month_query, dict) and isinstance(month_query.get("$or"), list):
                    month_or_clauses.extend(month_query["$or"])
                else:
                    month_or_clauses.append(month_query)
            if month_or_clauses:
                query_parts.append({"$or": month_or_clauses})

    # Include historical payments previously deactivated with their students.
    inactive_students = await db.students.find(
        {"active": False}, {"_id": 0, "id": 1}
    ).to_list(None)
    inactive_student_ids = [student["id"] for student in inactive_students if student.get("id")]
    query_parts.append({"$or": [
        {"active": {"$ne": False}},
        {"student_id": {"$in": inactive_student_ids}},
    ]})

    # Class filter: resolve student ids for the given class(es), including separated students.
    if class_name:
        classes = [c.strip() for c in str(class_name).split(",") if c.strip()]
        if classes:
            students_cursor = await db.students.find({"class_name": {"$in": classes}}, {"_id": 0, "id": 1}).to_list(None)
            student_ids = [s.get("id") for s in students_cursor if s.get("id")]
            if not student_ids:
                return []
            query_parts.append({"student_id": {"$in": student_ids}})

    # Combine query parts
    if len(query_parts) == 0:
        final_query = {}
    elif len(query_parts) == 1:
        final_query = query_parts[0]
    else:
        final_query = {"$and": query_parts}

    payments = await db.payments.find(final_query, {"_id": 0}).to_list(1000)
    student_ids = list({payment["student_id"] for payment in payments if payment.get("student_id")})
    students = await db.students.find(
        {"id": {"$in": student_ids}},
        {"_id": 0, "id": 1, "name": 1, "roll_number": 1, "class_name": 1},
    ).to_list(None)
    students_by_id = {student["id"]: student for student in students}
    for payment in payments:
        payment['paid_at'] = payment['paid_at'].isoformat() if isinstance(payment['paid_at'], datetime) else payment['paid_at']
        payment["student"] = students_by_id.get(payment.get("student_id"))
    return payments


@api_router.post("/admin/students/{student_id}/mark-paid", response_model=dict)
async def mark_student_paid_offline(student_id: str, request: OfflinePaymentRequest, current_user: dict = Depends(get_admin_user)):
    admin_doc = await get_admin_doc_or_403(current_user)
    if not has_permission(admin_doc, "can_record_offline_payment"):
        raise HTTPException(status_code=403, detail="You do not have permission to record offline payments")

    # Admins can mark a student's fees as paid using an offline receipt number.
    student = await db.students.find_one({"id": student_id}, {"_id": 0})
    if not student:
        raise HTTPException(status_code=404, detail="Student not found")
    if student.get("active") is False and not student.get("fee_charge_stop_month"):
        raise HTTPException(status_code=400, detail="Cannot record fees for a previously deactivated student without a fee cutoff")

    now = datetime.now(timezone.utc)
    requested_months = normalize_month_keys(request.selected_months)
    if not requested_months and request.paid_for_month:
        requested_months = normalize_month_keys([request.paid_for_month])
    stop_month = student.get("fee_charge_stop_month") if student.get("active") is False else None
    if stop_month and any(month >= stop_month for month in requested_months):
        raise HTTPException(status_code=400, detail="Fees are not charged from the separation processing month")

    # Build fee breakup and amount (future months allowed for admin advance payment)
    fee = await build_fee_breakup(student, student_id, requested_months or None, allow_future_months=True)
    due_months = set(fee.get("breakup", {}).get("meta", {}).get("due_months", []))
    current_month = month_key(now)
    if any(month > current_month and month not in due_months for month in requested_months):
        raise HTTPException(status_code=400, detail="Fee already paid for one of the selected future months")
    billed_months = normalize_month_keys(fee.get("breakup", {}).get("meta", {}).get("selected_months"))
    if not billed_months:
        billed_months = normalize_month_keys(fee.get("breakup", {}).get("meta", {}).get("due_months"))
    if not billed_months:
        billed_months = [month_key(now)]

    # Prevent duplicate payments only when a selected month has no remaining dues.
    for month_value in billed_months:
        if not await month_has_pending_fee(student, student_id, month_value, allow_future_months=True):
            raise HTTPException(status_code=400, detail="Fee already paid for one of the selected months")

    payable = float(fee.get("total_fee") or 0)
    if payable <= 0:
        raise HTTPException(status_code=400, detail="Invalid payable amount")

    if request.amount is not None and abs(request.amount - payable) > 0.01:
        raise HTTPException(status_code=400, detail="Amount mismatch")

    # Record payment with offline mode
    payment = FeePayment(
        student_id=student_id,
        amount=payable,
        payment_method="Offline",
        transaction_id=request.receipt,
        paid_for_month=billed_months[0],
        selected_months=billed_months,
        breakup=fee.get("breakup"),
        status="success",
    )

    doc = payment.model_dump()
    doc["paid_at"] = doc["paid_at"].isoformat()
    doc["payment_gateway"] = "offline"
    # Record admin who marked the payment
    admin = await db.admins.find_one({"id": current_user.get("user_id")}, {"_id": 0, "id": 1, "name": 1, "email": 1})
    admin_meta = None
    if admin:
        admin_meta = {"admin_id": admin.get("id"), "name": admin.get("name"), "email": admin.get("email")}
    else:
        admin_meta = {"admin_id": current_user.get("user_id")}
    doc["admin_marked_by"] = admin_meta
    if request.note:
        doc["note"] = request.note

    await db.payments.insert_one(doc)
    await db.students.update_one(
        {"id": student_id},
        {"$set": {"updated_at": datetime.now(timezone.utc).isoformat()}},
    )

    return {"message": "Offline payment recorded", "payment_id": payment.id, "admin_marked_by": admin_meta}

# Student routes
@api_router.get("/student/profile", response_model=StudentResponse)
async def get_student_profile(current_user: dict = Depends(get_current_user)):
    if current_user['user_type'] != 'student':
        raise HTTPException(status_code=403, detail="Student access required")
    
    student = await db.students.find_one(active_student_query({"id": current_user['user_id']}), {"_id": 0})
    if not student:
        raise HTTPException(status_code=404, detail="Student not found")
    
    student['created_at'] = student['created_at'].isoformat() if isinstance(student['created_at'], datetime) else student['created_at']
    student['updated_at'] = student['updated_at'].isoformat() if isinstance(student['updated_at'], datetime) else student['updated_at']
    if not student.get("academic_year"):
        try:
            created = student.get("created_at")
            if isinstance(created, datetime):
                created_dt = created
            else:
                iso_str = str(created).replace('Z', '+00:00')
                created_dt = datetime.fromisoformat(iso_str)
        except Exception:
            created_dt = datetime.now(timezone.utc)
        student["academic_year"] = academic_year_for(created_dt)

    # Compute fee status from actual dues so arrears are reflected correctly.
    try:
        fee_info = await build_fee_breakup(student, student.get("id"))
        student["fee_amount"] = float(fee_info.get("total_fee") or 0)
        student["fee_status"] = "pending" if student["fee_amount"] > 0 else "paid"
    except Exception:
        student["fee_amount"] = float(student.get("fee_amount") or 0)
        student["fee_status"] = "pending" if student["fee_amount"] > 0 else "paid"

    return StudentResponse(**student)

async def unpaid_future_months(student: dict, student_id: str, months: List[str]) -> List[str]:
    if not months:
        return []
    fee = await build_fee_breakup(student, student_id, [months[-1]], allow_future_months=True)
    due_months = set(fee["breakup"]["meta"]["due_months"])
    return [month for month in months if month in due_months]

@api_router.get("/admin/students/{student_id}/available-advance-months")
async def get_available_advance_months(student_id: str, current_user: dict = Depends(get_admin_user)):
    student = await db.students.find_one(active_student_query({"id": student_id}), {"_id": 0})
    if not student:
        raise HTTPException(status_code=404, detail="Student not found")
    current_month = month_start(datetime.now(timezone.utc))
    months = [month_key(add_months(current_month, offset)) for offset in range(1, 7)]
    return {"months": await unpaid_future_months(student, student_id, months)}

async def student_fee_quote(student: dict, student_id: str, future_months: List[str]) -> dict:
    current_month = month_key(datetime.now(timezone.utc))
    academic_months = month_keys_in_current_academic_year()
    future_in_year = [month for month in academic_months if month > current_month]
    pending = await build_fee_breakup(student, student_id)
    available = await unpaid_future_months(student, student_id, future_in_year)

    normalized = normalize_month_keys(future_months)
    if len(normalized) != len(future_months) or normalized != available[:len(normalized)]:
        raise HTTPException(status_code=400, detail="Choose consecutive unpaid future months")

    if normalized:
        pending_months = pending["breakup"]["meta"]["selected_months"]
        fee = await build_fee_breakup(
            student, student_id, pending_months + normalized, allow_future_months=True
        )
    else:
        fee = pending
    return {"pending_fee": pending, "fee": fee, "available_future_months": available}

@api_router.post("/student/fee-quote")
async def get_student_fee_quote(request: StudentFeeQuoteRequest, current_user: dict = Depends(get_current_user)):
    if current_user["user_type"] != "student":
        raise HTTPException(status_code=403, detail="Student access required")
    student = await db.students.find_one(active_student_query({"id": current_user["user_id"]}), {"_id": 0})
    if not student:
        raise HTTPException(status_code=404, detail="Student not found")
    return await student_fee_quote(student, current_user["user_id"], request.future_months)

@api_router.post("/razorpay/create-order")
async def create_razorpay_order(order_request: RazorpayOrderRequest, current_user: dict = Depends(get_current_user)):
    if current_user['user_type'] != 'student':
        raise HTTPException(status_code=403, detail="Student access required")
    if razorpay_client is None:
        raise HTTPException(status_code=500, detail="Razorpay not configured")

    student = await db.students.find_one(active_student_query({"id": current_user['user_id']}), {"_id": 0})
    if not student:
        raise HTTPException(status_code=404, detail="Student not found")

    quote = await student_fee_quote(student, current_user['user_id'], order_request.future_months)
    fee = quote["fee"]
    payable = float(fee.get("total_fee") or 0)
    if payable <= 0:
        raise HTTPException(status_code=400, detail="Invalid payable amount")
    if abs(order_request.amount - payable) > 0.01:
        raise HTTPException(status_code=400, detail="Amount mismatch")

    receipt = (order_request.receipt or f"fee_{current_user['user_id'][:8]}_{uuid.uuid4().hex[:8]}").strip()
    if len(receipt) > 40:
        receipt = receipt[:40]

    order_data = {
        "amount": int(round(payable * 100)),
        "currency": "INR",
        "receipt": receipt,
        "payment_capture": 1,
    }
    try:
        order = razorpay_client.order.create(order_data)
    except Exception as exc:
        logger.exception("Razorpay order creation failed for student %s", current_user['user_id'])
        raise HTTPException(status_code=500, detail=f"Razorpay order creation failed: {str(exc)}")

    await db.razorpay_orders.insert_one({
        "_id": order["id"],
        "student_id": current_user["user_id"],
        "amount": int(round(payable * 100)),
        "breakup": fee["breakup"],
        "created_at": datetime.now(timezone.utc).isoformat(),
    })

    return {
        "id": order["id"],
        "amount": order["amount"],
        "currency": order["currency"],
        "receipt": order["receipt"],
        "status": order["status"],
        "key_id": RAZORPAY_KEY_ID,
    }

@api_router.post("/razorpay/verify")
async def verify_razorpay_payment(request: RazorpayPaymentVerificationRequest, current_user: dict = Depends(get_current_user)):
    if current_user['user_type'] != 'student':
        raise HTTPException(status_code=403, detail="Student access required")
    if razorpay_client is None:
        raise HTTPException(status_code=500, detail="Razorpay not configured")

    student = await db.students.find_one(active_student_query({"id": current_user['user_id']}), {"_id": 0})
    if not student:
        raise HTTPException(status_code=404, detail="Student not found")

    try:
        razorpay_client.utility.verify_payment_signature({
            "razorpay_order_id": request.razorpay_order_id,
            "razorpay_payment_id": request.razorpay_payment_id,
            "razorpay_signature": request.razorpay_signature,
        })
    except Exception as exc:
        logger.exception("Razorpay signature verification failed for student %s", current_user['user_id'])
        raise HTTPException(status_code=400, detail="Payment signature verification failed")

    order = await db.razorpay_orders.find_one({"_id": request.razorpay_order_id, "student_id": current_user["user_id"]})
    if not order:
        raise HTTPException(status_code=404, detail="Payment order not found")
    existing = await db.payments.find_one({"_id": request.razorpay_order_id}, {"_id": 0})
    if existing:
        if existing.get("transaction_id") != request.razorpay_payment_id:
            raise HTTPException(status_code=400, detail="Order already has a different payment")
        return {"message": "Fee payment successful", "payment_id": existing["id"], "breakup": existing["breakup"]}
    try:
        gateway_payment = razorpay_client.payment.fetch(request.razorpay_payment_id)
    except Exception:
        logger.exception("Razorpay payment lookup failed for student %s", current_user["user_id"])
        raise HTTPException(status_code=502, detail="Unable to confirm payment with Razorpay")
    if (
        gateway_payment.get("order_id") != request.razorpay_order_id
        or gateway_payment.get("amount") != order["amount"]
        or gateway_payment.get("currency") != "INR"
        or gateway_payment.get("status") != "captured"
    ):
        raise HTTPException(status_code=400, detail="Payment has not been captured for this order")

    payable = order["amount"] / 100
    breakup = order["breakup"]
    selected_months = normalize_month_keys(breakup.get("meta", {}).get("selected_months"))
    payment = FeePayment(
        student_id=current_user['user_id'],
        amount=payable,
        payment_method="Razorpay",
        transaction_id=request.razorpay_payment_id,
        paid_for_month=selected_months[0] if selected_months else month_key(datetime.now(timezone.utc)),
        selected_months=selected_months,
        breakup=breakup,
    )
    doc = payment.model_dump()
    doc["payment_gateway"] = "Razorpay"
    doc["razorpay_order_id"] = request.razorpay_order_id
    doc["razorpay_signature"] = request.razorpay_signature
    doc["paid_at"] = doc["paid_at"].isoformat()
    doc["_id"] = request.razorpay_order_id

    try:
        await db.payments.insert_one(doc)
    except DuplicateKeyError:
        existing = await db.payments.find_one({"_id": request.razorpay_order_id}, {"_id": 0})
        if not existing or existing.get("transaction_id") != request.razorpay_payment_id:
            raise HTTPException(status_code=409, detail="Order already has a different payment")
        return {"message": "Fee payment successful", "payment_id": existing["id"], "breakup": existing["breakup"]}
    await db.students.update_one(
        active_student_query({"id": current_user['user_id']}),
        {"$set": {"updated_at": datetime.now(timezone.utc).isoformat()}},
    )

    return {"message": "Fee payment successful", "payment_id": payment.id, "breakup": breakup}

@api_router.post("/student/change-password")
async def change_password(request: PasswordChangeRequest, current_user: dict = Depends(get_current_user)):
    if current_user['user_type'] != 'student':
        raise HTTPException(status_code=403, detail="Student access required")
    
    student = await db.students.find_one(active_student_query({"id": current_user['user_id']}), {"_id": 0})
    if not student:
        raise HTTPException(status_code=404, detail="Student not found")
    
    if not verify_password(request.old_password, student['password_hash']):
        raise HTTPException(status_code=400, detail="Incorrect old password")
    
    new_hash = hash_password(request.new_password)
    await db.students.update_one(
        active_student_query({"id": current_user['user_id']}),
        {"$set": {"password_hash": new_hash, "updated_at": datetime.now(timezone.utc).isoformat()}}
    )
    return {"message": "Password changed successfully"}

@api_router.post("/student/pay-fee", response_model=dict)
async def pay_fee(payment_data: FeePaymentCreate, current_user: dict = Depends(get_current_user)):
    if current_user['user_type'] != 'student':
        raise HTTPException(status_code=403, detail="Student access required")
    
    student = await db.students.find_one(active_student_query({"id": current_user['user_id']}), {"_id": 0})
    if not student:
        raise HTTPException(status_code=404, detail="Student not found")
    
    # Month-based payment: allow paying again in future months, but block duplicates in the same month.
    now = datetime.now(timezone.utc)
    current_month = month_key(now)
    if not await month_has_pending_fee(student, current_user["user_id"], current_month):
        raise HTTPException(status_code=400, detail="Fee already paid for this month")

    fee = await build_fee_breakup(student, current_user["user_id"])
    payable = float(fee.get("total_fee") or 0)
    requested = float(payment_data.amount or 0)
    if payable <= 0:
        raise HTTPException(status_code=400, detail="Invalid payable amount")
    if abs(requested - payable) > 0.01:
        raise HTTPException(status_code=400, detail="Amount mismatch")
    
    payment = FeePayment(
        student_id=current_user['user_id'],
        amount=payable,
        transaction_id=payment_data.transaction_id,
        paid_for_month=current_month,
        breakup=fee.get("breakup"),
    )
    
    doc = payment.model_dump()
    doc['paid_at'] = doc['paid_at'].isoformat()
    
    await db.payments.insert_one(doc)
    # Don't persist a sticky fee_status; fee status is month-based and computed from payments.
    await db.students.update_one(
        active_student_query({"id": current_user["user_id"]}),
        {"$set": {"updated_at": datetime.now(timezone.utc).isoformat()}},
    )
    
    return {"message": "Fee payment successful", "payment_id": payment.id, "breakup": fee.get("breakup")}

@api_router.get("/student/payments", response_model=List[dict])
async def get_student_payments(current_user: dict = Depends(get_current_user)):
    if current_user['user_type'] != 'student':
        raise HTTPException(status_code=403, detail="Student access required")

    student = await db.students.find_one(active_student_query({"id": current_user['user_id']}), {"_id": 0, "id": 1})
    if not student:
        raise HTTPException(status_code=404, detail="Student not found")
    
    payments = await db.payments.find(active_payment_query({"student_id": current_user['user_id']}), {"_id": 0}).to_list(100)
    for payment in payments:
        payment['paid_at'] = payment['paid_at'].isoformat() if isinstance(payment['paid_at'], datetime) else payment['paid_at']
    return payments

@api_router.get("/student/payments/{payment_id}/receipt")
async def download_student_payment_receipt(payment_id: str, current_user: dict = Depends(get_current_user)):
    if current_user['user_type'] != 'student':
        raise HTTPException(status_code=403, detail="Student access required")

    student_id = current_user['user_id']
    student = await db.students.find_one(active_student_query({"id": student_id}), {"_id": 0})
    if not student:
        raise HTTPException(status_code=404, detail="Student not found")

    payment = await db.payments.find_one(
        active_payment_query({"id": payment_id, "student_id": student_id}),
        {"_id": 0},
    )
    if not payment or str(payment.get("status") or "success").lower() != "success":
        raise HTTPException(status_code=404, detail="Successful payment not found")

    logo_path = ROOT_DIR.parent / "frontend" / "public" / "arunoday_logo.jpeg"
    if not logo_path.is_file():
        logger.error("School logo is missing: %s", logo_path)
        raise HTTPException(status_code=500, detail="School logo is unavailable")

    styles = getSampleStyleSheet()
    school_style = ParagraphStyle(
        "ReceiptSchool",
        parent=styles["Heading1"],
        fontName="Helvetica-Bold",
        fontSize=16,
        leading=19,
        textColor=colors.HexColor("#14213d"),
        alignment=TA_CENTER,
        spaceAfter=3,
    )
    centered_style = ParagraphStyle(
        "ReceiptCentered",
        parent=styles["Normal"],
        alignment=TA_CENTER,
        fontSize=9,
        leading=12,
    )
    title_style = ParagraphStyle(
        "ReceiptTitle",
        parent=styles["Heading2"],
        alignment=TA_CENTER,
        fontSize=13,
        leading=16,
        spaceBefore=12,
        spaceAfter=12,
        textColor=colors.HexColor("#14213d"),
    )
    normal_style = ParagraphStyle(
        "ReceiptNormal",
        parent=styles["Normal"],
        fontSize=9,
        leading=12,
    )
    label_style = ParagraphStyle(
        "ReceiptLabel",
        parent=normal_style,
        textColor=colors.HexColor("#4b5563"),
    )

    def safe_text(value: object) -> str:
        return escape(str(value if value is not None else "-"))

    def amount_text(value: object) -> str:
        try:
            return f"Rs. {float(value or 0):,.2f}"
        except (TypeError, ValueError):
            return "Rs. 0.00"

    paid_at = payment.get("paid_at")
    try:
        if isinstance(paid_at, datetime):
            paid_datetime = paid_at
        else:
            paid_datetime = datetime.fromisoformat(str(paid_at).replace("Z", "+00:00"))
        if paid_datetime.tzinfo is None:
            paid_datetime = paid_datetime.replace(tzinfo=timezone.utc)
        paid_at_text = paid_datetime.astimezone(timezone.utc).strftime("%d %b %Y, %I:%M %p UTC")
    except (TypeError, ValueError):
        paid_at_text = safe_text(paid_at)

    breakup = payment.get("breakup") or {}
    fee_items = breakup.get("sum") or {}
    sub_items = breakup.get("subs") or {}
    fee_labels = (
        ("admission_fee", "Admission Fee"),
        ("annual_fee", "Annual Fee"),
        ("tuition_fee", "Tuition Fee"),
        ("bus_fee", "Bus Fee"),
        ("late_fee", "Late Fee"),
        ("caution_money", "Caution Money"),
    )
    covered_months = (
        normalize_month_keys(payment.get("selected_months"))
        or normalize_month_keys((breakup.get("meta") or {}).get("selected_months"))
    )
    if not covered_months:
        paid_month = normalize_month_key(payment.get("paid_for_month"))
        if paid_month:
            covered_months = [paid_month]

    buffer = BytesIO()
    document = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        rightMargin=18 * mm,
        leftMargin=18 * mm,
        topMargin=16 * mm,
        bottomMargin=16 * mm,
        title=f"Fee receipt - {student.get('name', 'Student')}",
    )
    logo = PDFImage(str(logo_path), width=27 * mm, height=29 * mm, kind="proportional")
    school_details = [
        Paragraph("Arunoday Vidyalay", school_style),
        Paragraph(
            "29/1902 Saraynamu, Shekhanpur Milkipur, Ayodhya, U.P. - 224158",
            centered_style,
        ),
        Paragraph("Contact: 7518466635, 8765442626", centered_style),
        Paragraph("arunodayvidyalay2022@gmail.com", centered_style),
    ]
    header = Table([[logo, school_details]], colWidths=[35 * mm, document.width - 35 * mm])
    header.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("ALIGN", (0, 0), (0, 0), "CENTER"),
        ("LINEBELOW", (0, 0), (-1, -1), 1, colors.HexColor("#14213d")),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 10),
    ]))

    student_rows = [
        [Paragraph("<b>Student Name</b>", label_style), Paragraph(safe_text(student.get("name")), normal_style)],
        [Paragraph("<b>Enrollment No.</b>", label_style), Paragraph(safe_text(student.get("enrollment_number")), normal_style)],
        [Paragraph("<b>Father's Name</b>", label_style), Paragraph(safe_text(student.get("parent_name")), normal_style)],
        [Paragraph("<b>Roll No.</b>", label_style), Paragraph(safe_text(student.get("roll_number")), normal_style)],
        [Paragraph("<b>Bus Number</b>", label_style), Paragraph(safe_text(student.get("bus_number") if str(student.get("bus_opted") or "").lower() == "yes" and student.get("bus_number") else "N/A"), normal_style)],
        [Paragraph("<b>Class / Section</b>", label_style), Paragraph(safe_text(f"{student.get('class_name', '-')} / {student.get('section', '-')}"), normal_style)],
        [Paragraph("<b>Academic Year</b>", label_style), Paragraph(safe_text(student.get("academic_year")), normal_style)],
        [Paragraph("<b>Receipt No.</b>", label_style), Paragraph(safe_text(payment.get("id")), normal_style)],
        [Paragraph("<b>Payment Date</b>", label_style), Paragraph(paid_at_text, normal_style)],
        [Paragraph("<b>Transaction ID</b>", label_style), Paragraph(safe_text(payment.get("transaction_id")), normal_style)],
        [Paragraph("<b>Payment Method</b>", label_style), Paragraph(safe_text(payment.get("payment_method") or payment.get("payment_gateway")), normal_style)],
    ]
    if covered_months:
        student_rows.append([
            Paragraph("<b>Fee Period</b>", label_style),
            Paragraph(safe_text(", ".join(covered_months)), normal_style),
        ])
    student_table = Table(student_rows, colWidths=[45 * mm, document.width - 45 * mm])
    student_table.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("BACKGROUND", (0, 0), (0, -1), colors.HexColor("#f3f4f6")),
        ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#d1d5db")),
        ("LEFTPADDING", (0, 0), (-1, -1), 7),
        ("RIGHTPADDING", (0, 0), (-1, -1), 7),
        ("TOPPADDING", (0, 0), (-1, -1), 6),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
    ]))

    fee_rows = [["Fee Particulars", "Amount (INR)"]]
    for key, label in fee_labels:
        value = float(fee_items.get(key) or 0)
        if value:
            fee_rows.append([label, amount_text(value)])
    for key, value in sub_items.items():
        if value:
            label = "Concession" if key == "concession" else str(key).replace("_", " ").title()
            fee_rows.append([label, f"- {amount_text(value)}"])
    fee_rows.append(["Total Paid", amount_text(payment.get("amount"))])
    fee_table = Table(fee_rows, colWidths=[document.width * 0.68, document.width * 0.32])
    fee_table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#14213d")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
        ("FONTNAME", (0, -1), (-1, -1), "Helvetica-Bold"),
        ("BACKGROUND", (0, -1), (-1, -1), colors.HexColor("#e8eef7")),
        ("ALIGN", (1, 1), (1, -1), "RIGHT"),
        ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#d1d5db")),
        ("LEFTPADDING", (0, 0), (-1, -1), 8),
        ("RIGHTPADDING", (0, 0), (-1, -1), 8),
        ("TOPPADDING", (0, 0), (-1, -1), 7),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
    ]))

    document.build([
        header,
        Paragraph("FEE PAYMENT RECEIPT", title_style),
        student_table,
        Spacer(1, 12),
        fee_table,
        Spacer(1, 18),
        Paragraph("This is a computer-generated receipt.", centered_style),
    ])
    filename_id = re.sub(r"[^A-Za-z0-9_-]", "", str(payment.get("id") or payment_id)) or "payment"
    return Response(
        content=buffer.getvalue(),
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="fee-receipt-{filename_id}.pdf"'},
    )

# Public routes
@api_router.post("/contact")
async def contact_form(form: ContactForm):
    doc = form.model_dump()
    doc['id'] = str(uuid.uuid4())
    doc['created_at'] = datetime.now(timezone.utc).isoformat()
    await db.contacts.insert_one(doc)
    return {"message": "Thank you for contacting us. We will get back to you soon."}

# Include the router in the main app
app.include_router(api_router)

origins = os.environ.get("CORS_ORIGINS", "http://localhost:3000").split(",")
app.add_middleware(
    CORSMiddleware,
    allow_credentials=True,
    allow_origins=[o.strip() for o in origins],
    allow_methods=["*"],
    allow_headers=["*"],
)


# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)

@app.on_event("shutdown")
async def shutdown_db_client():
    client.close()

def is_within_academic_year(date_to_check: datetime) -> bool:
    # Current academic year: April -> March.
    now = datetime.now(timezone.utc)
    start_year = now.year if now.month >= 4 else now.year - 1
    start = datetime(start_year, 4, 1, tzinfo=timezone.utc)
    end = datetime(start_year + 1, 3, 31, 23, 59, 59, tzinfo=timezone.utc)
    return start <= date_to_check <= end

def academic_year_for(date_to_check: datetime) -> str:
    # Indian academic year: April -> March.
    year = date_to_check.year
    if date_to_check.month >= 4:
        start_year = year
        end_year = year + 1
    else:
        start_year = year - 1
        end_year = year
    return f"{start_year}-{str(end_year)[-2:]}"

def academic_year_start(academic_year: Optional[str]) -> Optional[datetime]:
    if not academic_year:
        return None
    try:
        start_year = int(str(academic_year).split("-")[0])
    except Exception:
        return None
    return datetime(start_year, 4, 1, tzinfo=timezone.utc)

def academic_year_end_month(academic_year: Optional[str]) -> Optional[datetime]:
    # Academic year ends in March of the next calendar year.
    if not academic_year:
        return None
    try:
        start_year = int(str(academic_year).split("-")[0])
    except Exception:
        return None
    return datetime(start_year + 1, 3, 1, tzinfo=timezone.utc)

def current_academic_year_bounds() -> tuple[datetime, datetime]:
    now = datetime.now(timezone.utc)
    start_year = now.year if now.month >= 4 else now.year - 1
    start = datetime(start_year, 4, 1, tzinfo=timezone.utc)
    end = datetime(start_year + 1, 3, 1, tzinfo=timezone.utc)
    return start, end

def is_in_current_academic_year(month_value: str) -> bool:
    month_dt = month_key_to_datetime(month_value)
    if not month_dt:
        return False
    start, end = current_academic_year_bounds()
    return start <= month_dt <= end

def is_in_current_academic_year_to_current_month(month_value: str) -> bool:
    month_dt = month_key_to_datetime(month_value)
    if not month_dt:
        return False
    start, _ = current_academic_year_bounds()
    now_month = month_start(datetime.now(timezone.utc))
    return start <= month_dt <= now_month

def month_start(dt: datetime) -> datetime:
    return datetime(dt.year, dt.month, 1, tzinfo=dt.tzinfo or timezone.utc)

def add_months(dt: datetime, months: int) -> datetime:
    total_months = (dt.year * 12 + (dt.month - 1)) + months
    year = total_months // 12
    month = (total_months % 12) + 1
    return datetime(year, month, 1, tzinfo=dt.tzinfo or timezone.utc)

def month_key(dt: datetime) -> str:
    return f"{dt.year:04d}-{dt.month:02d}"

def normalize_month_key(value: object) -> Optional[str]:
    raw_value = str(value or "").strip()
    if not re.fullmatch(r"\d{4}-\d{1,2}", raw_value):
        return None
    try:
        year_text, month_text = raw_value.split("-", 1)
        year = int(year_text)
        month = int(month_text)
    except Exception:
        return None
    if 1 <= month <= 12:
        return f"{year:04d}-{month:02d}"
    return None

def month_key_to_datetime(month_value: str) -> Optional[datetime]:
    normalized = normalize_month_key(month_value)
    if not normalized:
        return None
    year_text, month_text = normalized.split("-", 1)
    return datetime(int(year_text), int(month_text), 1, tzinfo=timezone.utc)

def normalize_month_keys(values: Optional[List[str]]) -> List[str]:
    if not isinstance(values, list):
        return []
    normalized_values: List[str] = []
    seen = set()
    for value in values:
        normalized = normalize_month_key(value)
        if normalized and normalized not in seen:
            normalized_values.append(normalized)
            seen.add(normalized)
    return normalized_values

def month_keys_in_current_academic_year() -> List[str]:
    start, end = current_academic_year_bounds()
    keys: List[str] = []
    cursor = month_start(start)
    end_month = month_start(end)
    while cursor <= end_month:
        keys.append(month_key(cursor))
        cursor = add_months(cursor, 1)
    return keys

def payment_month_match_query(month: str) -> dict:
    # Supports:
    # - New docs: explicit paid_for_month="YYYY-MM"
    # - Multi-month docs: selected_months contains the covered month
    # - Older docs: paid_at stored as an ISO string (prefix match)
    # - Some older docs: paid_at stored as a datetime (range match)
    normalized_month = normalize_month_key(month) or month
    start = end = None
    try:
        y, m = normalized_month.split("-", 1)
        year = int(y)
        mon = int(m)
        start = datetime(year, mon, 1, tzinfo=timezone.utc)
        end = datetime(year + (1 if mon == 12 else 0), 1 if mon == 12 else mon + 1, 1, tzinfo=timezone.utc)
    except Exception:
        pass

    ors = [
        {"paid_for_month": normalized_month},
        {"selected_months": normalized_month},
        {"breakup.meta.selected_months": normalized_month},
        {"paid_for_month": {"$exists": False}, "paid_at": {"$regex": f"^{normalized_month}"}},
    ]
    if start and end:
        ors.append({"paid_for_month": {"$exists": False}, "selected_months": {"$exists": False}, "paid_at": {"$gte": start, "$lt": end}})

    return {"$or": ors}

def payment_selected_months(payment: dict) -> List[str]:
    selected_months = normalize_month_keys(payment.get("selected_months"))
    if selected_months:
        return selected_months

    breakup = payment.get("breakup")
    meta = breakup.get("meta") if isinstance(breakup, dict) else None
    return normalize_month_keys(meta.get("selected_months")) if isinstance(meta, dict) else []

def months_between(a: datetime, b: datetime) -> int:
    # Number of whole month boundaries between a and b (both expected at month starts).
    return (b.year - a.year) * 12 + (b.month - a.month)

def payment_covered_months(payment: dict) -> List[datetime]:
    selected_months = payment_selected_months(payment)
    covered_months = [month_key_to_datetime(month_value) for month_value in selected_months]
    covered_months = [month for month in covered_months if month is not None]
    if covered_months:
        return covered_months

    paid_for_month = normalize_month_key(payment.get("paid_for_month"))
    if paid_for_month:
        month_value = month_key_to_datetime(paid_for_month)
        if month_value:
            return [month_value]

    paid_at = payment.get("paid_at")
    try:
        if isinstance(paid_at, datetime):
            return [month_start(paid_at)]
        if isinstance(paid_at, str) and paid_at:
            iso_str = paid_at.replace('Z', '+00:00')
            return [month_start(datetime.fromisoformat(iso_str))]
    except Exception:
        return []
    return []

def payment_month_value(payment: dict) -> Optional[datetime]:
    covered_months = payment_covered_months(payment)
    return min(covered_months) if covered_months else None

def payment_breakup_sum(payment: dict) -> dict:
    breakup = payment.get("breakup") or {}
    sum_items = breakup.get("sum") or {}
    return sum_items if isinstance(sum_items, dict) else {}

def payment_breakup_subs(payment: dict) -> dict:
    breakup = payment.get("breakup") or {}
    subs_items = breakup.get("subs") or {}
    return subs_items if isinstance(subs_items, dict) else {}

def parse_bool(value) -> bool:
    if isinstance(value, bool):
        return value
    return str(value or "").strip().lower() in {"1", "true", "yes", "y", "on"}

async def build_paid_fee_summary(student: dict, student_id: str) -> dict:
    created_raw = student.get("created_at")
    try:
        if isinstance(created_raw, datetime):
            created_at = created_raw
        else:
            iso_str = str(created_raw).replace('Z', '+00:00')
            created_at = datetime.fromisoformat(iso_str)
    except Exception:
        created_at = datetime.now(timezone.utc)

    current_month = month_start(datetime.now(timezone.utc))
    join_month = month_start(created_at)
    academic_start = academic_year_start(student.get("academic_year"))
    base_due_month = academic_start or join_month
    if base_due_month < join_month:
        base_due_month = join_month

    payments = await db.payments.find(
        active_payment_query({"student_id": student_id}),
        {"_id": 0, "paid_for_month": 1, "selected_months": 1, "paid_at": 1, "status": 1, "amount": 1, "breakup": 1},
    ).to_list(1000)

    sum_items = {
        "admission_fee": 0.0,
        "annual_fee": 0.0,
        "tuition_fee": 0.0,
        "bus_fee": 0.0,
        "late_fee": 0.0,
        "caution_money": 0.0,
        "other_fee": 0.0,
    }
    subs_items = {
        "concession": 0.0,
    }

    for payment in payments:
        if str(payment.get("status") or "success").lower() != "success":
            continue

        payment_month = payment_month_value(payment)
        if payment_month is None or payment_month < base_due_month or payment_month > current_month:
            continue

        breakup_sum = payment_breakup_sum(payment)
        breakup_subs = payment_breakup_subs(payment)

        if breakup_sum:
            for key, raw_value in breakup_sum.items():
                try:
                    amount = float(raw_value or 0)
                except Exception:
                    amount = 0.0
                if key in sum_items:
                    sum_items[key] += amount
                else:
                    sum_items["other_fee"] += amount
        else:
            try:
                sum_items["other_fee"] += float(payment.get("amount") or 0)
            except Exception:
                pass

        for key, raw_value in breakup_subs.items():
            try:
                amount = float(raw_value or 0)
            except Exception:
                amount = 0.0
            if key in subs_items:
                subs_items[key] += amount

    sum_items = {key: round(value, 2) for key, value in sum_items.items()}
    subs_items = {key: round(value, 2) for key, value in subs_items.items()}
    total_paid = round(sum(sum_items.values()) - sum(subs_items.values()), 2)

    return {
        "total_paid": total_paid,
        "tuition_fee": sum_items["tuition_fee"],
        "bus_fee": sum_items["bus_fee"],
        "annual_fee": sum_items["annual_fee"],
        "admission_fee": sum_items["admission_fee"],
        "late_fee": sum_items["late_fee"],
        "caution_money": sum_items["caution_money"],
        "concession": subs_items["concession"],
        "concession_percent": None,
        "concession_reason": None,
        "breakup": {
            "sum": sum_items,
            "subs": subs_items,
            "total": total_paid,
            "meta": {
                "period": {
                    "from": month_key(base_due_month),
                    "to": month_key(current_month),
                },
            },
        },
    }

def calculate_late_fee(unpaid_due_months: List[datetime], now: datetime) -> float:
    # April, May and June dues are exempt from late fee.
    exempt_months = {4, 5, 6}
    current_month = month_start(now)
    late_fee = 0.0

    for due_month in unpaid_due_months:
        due_month_start = month_start(due_month)
        if due_month_start.month in exempt_months or due_month_start > current_month:
            continue

        if due_month_start < current_month:
            late_fee += 100.0
        elif now.day >= 16:
            late_fee += 50.0

    return round(late_fee, 2)

async def build_fee_breakup(student: dict, student_id: str, selected_months: Optional[List[str]] = None, allow_future_months: bool = False) -> dict:
    admission = 0
    caution = 0

    created_raw = student.get("created_at")
    try:
        if isinstance(created_raw, datetime):
            created_at = created_raw
        else:
            # Handle ISO 8601 with Z suffix (replace Z with +00:00)
            iso_str = str(created_raw).replace('Z', '+00:00')
            created_at = datetime.fromisoformat(iso_str)
    except Exception:
        created_at = datetime.now(timezone.utc)

    payments = await db.payments.find(
        active_payment_query({"student_id": student_id}),
        {"_id": 0, "paid_for_month": 1, "selected_months": 1, "paid_at": 1, "status": 1, "breakup": 1},
    ).to_list(1000)

    total = 0.0
    now = datetime.now(timezone.utc)
    current_month = month_start(now)

    # Extend the fee timeline to cover explicitly requested future months (admin advance payment).
    upper_bound = current_month
    if allow_future_months and selected_months:
        for sm in selected_months:
            sm_dt = month_key_to_datetime(sm)
            if sm_dt is not None and sm_dt > current_month:
                upper_bound = max(upper_bound, sm_dt)

    fee_now = now
    stop_month = None
    if student.get("active") is False and student.get("fee_charge_stop_month"):
        stop_month = month_key_to_datetime(student["fee_charge_stop_month"])
        if stop_month is None:
            raise ValueError("Invalid student fee charge stop month")
        upper_bound = min(upper_bound, add_months(stop_month, -1))
        separated_at = student.get("separated_at")
        if not separated_at:
            raise ValueError("Missing student separation timestamp")
        fee_now = datetime.fromisoformat(str(separated_at).replace("Z", "+00:00"))

    join_month = month_start(created_at)

    # Existing records without admission_month continue using created_at month.
    admission_month = month_key_to_datetime(str(student.get("admission_month") or ""))
    if admission_month is not None:
        join_month = admission_month

    academic_start = academic_year_start(student.get("academic_year"))
    base_due_month = academic_start or join_month
    if base_due_month < join_month:
        base_due_month = join_month

    class_name = student.get("class_name")
    class_name_norm = str(class_name or "").strip().upper()
    tuition_by_class = {
        "NURSERY": 800,
        "LKG": 850,
        "JKG": 850,
        "UKG": 900,
        "SKG": 900,
        "1": 1000,
        "2": 1100,
        "3": 1200,
        "4": 1300,
        "5": 1400,
        "6": 1500,
        "7": 1600,
    }
    tuition = tuition_by_class.get(class_name_norm, 0)

    due_timeline = []
    cursor_month = base_due_month
    while cursor_month <= upper_bound:
        due_timeline.append(cursor_month)
        cursor_month = add_months(cursor_month, 1)

    paid_months = set()
    successful_payments = [
        payment
        for payment in payments
        if str(payment.get("status") or "success").lower() == "success"
    ]
    successful_payments.sort(key=lambda payment: payment_month_value(payment) or current_month)

    for payment in successful_payments:
        payment_months = payment_covered_months(payment)
        if not payment_months:
            continue

        breakup_sum = payment_breakup_sum(payment)

        # Legacy docs without breakup are treated as full-month payments.
        if not breakup_sum:
            for payment_month in payment_months:
                if payment_month < base_due_month or payment_month > upper_bound:
                    continue
                paid_months.add(payment_month)
            continue

        # If a payment carries an explicit list of covered months (e.g. admin advance/multi-month
        # offline payments), trust those months directly and skip the sequential tuition allocation.
        # The monthly_components block below will add the explicit months to paid_months.
        # Sequential allocation is only needed for legacy / single-month online payments that record
        # multiple months of tuition in one transaction without an explicit month list.
        has_explicit_months = bool(payment_selected_months(payment))

        # If a payment contains tuition for multiple months in one transaction,
        # map those months to the oldest unpaid due months up to the latest covered month.
        # Guard: only apply when the payment's month is within the current fee timeline;
        # payments from a different academic year (past or future) must not allocate
        # months in the current timeline via this heuristic.
        if not has_explicit_months:
            tuition_paid = float(breakup_sum.get("tuition_fee", 0) or 0)
            latest_payment_month = payment_months[-1]
            if tuition > 0 and tuition_paid > 0 and base_due_month <= latest_payment_month <= upper_bound:
                tuition_months_paid = max(1, int(round(tuition_paid / float(tuition))))
                allocatable_months = [
                    month
                    for month in due_timeline
                    if month <= latest_payment_month and month not in paid_months
                ]
                for month in allocatable_months[:tuition_months_paid]:
                    paid_months.add(month)

        monthly_components = (
            float(breakup_sum.get("tuition_fee", 0) or 0)
            + float(breakup_sum.get("bus_fee", 0) or 0)
            + float(breakup_sum.get("late_fee", 0) or 0)
            + float(breakup_sum.get("caution_money", 0) or 0)
        )

        # Admission/annual-only partial payments should not mark a month as fully settled.
        if monthly_components > 0:
            for payment_month in payment_months:
                if payment_month < base_due_month or payment_month > upper_bound:
                    continue
                paid_months.add(payment_month)

    tuition_due_month_list = []
    cursor_month = base_due_month
    while cursor_month <= upper_bound:
        if cursor_month not in paid_months:
            tuition_due_month_list.append(cursor_month)
        cursor_month = add_months(cursor_month, 1)

    configured_bus_start = month_key_to_datetime(str(student.get("bus_fee_start_month") or ""))
    if configured_bus_start is None:
        configured_bus_start = base_due_month
    if configured_bus_start < base_due_month:
        configured_bus_start = base_due_month

    one_time_fees_accrued = stop_month is None or base_due_month < stop_month
    if one_time_fees_accrued and student.get("new_student") == 'yes' and academic_year_for(created_at) == academic_year_for(fee_now):
        admission_paid = any(
            float(payment_breakup_sum(payment).get("admission_fee", 0) or 0) > 0
            for payment in payments
            if str(payment.get("status") or "success").lower() == "success"
        )
        if not admission_paid:
            admission = 1000
        total += admission

    annual_paid = False
    academic_year_end = add_months(academic_start, 12) if academic_start else add_months(base_due_month, 12)
    for payment in payments:
        if str(payment.get("status") or "success").lower() != "success":
            continue
        payment_month = payment_month_value(payment)
        if payment_month is None:
            continue
        if academic_year_end and not (base_due_month <= payment_month < academic_year_end):
            continue
        if float(payment_breakup_sum(payment).get("annual_fee", 0) or 0) > 0:
            annual_paid = True
            break

    annual = 0 if annual_paid or not one_time_fees_accrued else 1000
    total += annual

    bus_opted = str(student.get("bus_opted") or "").strip().lower()
    distance = student.get("distance_school")
    try:
        distance = max(0.0, float(distance))
    except Exception:
        distance = 0.0

    bus_due_month_list: List[datetime] = []

    # Bus fee applies only when the student has opted for bus service.
    if bus_opted != "yes" or distance <= 0:
        bus_paid_months = set()
        bus_fee_effective_from = None
    else:
        if distance < 2.5:
            bus_fee = 600
        elif distance < 5:
            bus_fee = 800
        elif distance < 7.5:
            bus_fee = 1000
        elif distance < 10:
            bus_fee = 1200
        else:
            bus_fee = 1400

        bus_paid_months = set()
        for payment in successful_payments:
            payment_months = payment_covered_months(payment)
            if not payment_months:
                continue

            breakup_sum = payment_breakup_sum(payment)
            if not breakup_sum:
                for payment_month in payment_months:
                    if base_due_month <= payment_month <= upper_bound:
                        bus_paid_months.add(payment_month)
                continue

            if float(breakup_sum.get("bus_fee", 0) or 0) <= 0:
                continue
            for payment_month in payment_months:
                if base_due_month <= payment_month <= upper_bound:
                    bus_paid_months.add(payment_month)

        stored_bus_overrides = student.get("bus_service_month_overrides")
        bus_overrides = stored_bus_overrides if isinstance(stored_bus_overrides, dict) else {}

        def bus_service_enabled(month: datetime) -> bool:
            key = month_key(month)
            if month.month >= 11 and key in bus_overrides and isinstance(bus_overrides[key], bool):
                return bus_overrides[key]
            return month >= configured_bus_start

        bus_fee_effective_from = base_due_month
        while bus_fee_effective_from <= upper_bound:
            if (
                not bus_service_enabled(bus_fee_effective_from)
                or bus_fee_effective_from in bus_paid_months
                or bus_fee_effective_from.month == 6
            ):
                bus_fee_effective_from = add_months(bus_fee_effective_from, 1)
                continue
            break

        cursor_month = base_due_month
        while cursor_month <= upper_bound:
            # Bus fee is waived for June (summer break); it is never due for that month.
            if bus_service_enabled(cursor_month) and cursor_month not in bus_paid_months and cursor_month.month != 6:
                bus_due_month_list.append(cursor_month)
            cursor_month = add_months(cursor_month, 1)

    due_month_map = {month_key(month): month for month in tuition_due_month_list}
    for month in bus_due_month_list:
        due_month_map[month_key(month)] = month
    due_month_list = sorted(due_month_map.values())

    selected_month_keys = normalize_month_keys(selected_months)
    if selected_month_keys:
        selected_due_month_list = [month for month in due_month_list if month_key(month) in set(selected_month_keys)]
    else:
        selected_due_month_list = due_month_list

    tuition_due_keys = {month_key(month) for month in tuition_due_month_list}
    selected_tuition_due_months = [month for month in selected_due_month_list if month_key(month) in tuition_due_keys]
    tuition_total = tuition * len(selected_tuition_due_months)
    total += tuition_total

    bus_due_keys = {month_key(month) for month in bus_due_month_list}
    selected_bus_due_months = [month for month in selected_due_month_list if month_key(month) in bus_due_keys]
    bus_fee_total = round(bus_fee * len(selected_bus_due_months), 2) if bus_opted == "yes" and distance > 0 else 0.0

    total += bus_fee_total

    # Late fee applies only to non-exempt due months; current month starts on the 16th.
    late_fee = calculate_late_fee(selected_due_month_list, fee_now) if len(selected_due_month_list) > 0 else 0.0
    total += late_fee

    try:
        class_num = int(class_name)
        is_existing_class_7 = str(student.get("new_student") or "").strip().lower() == "no" and class_num == 7
        if one_time_fees_accrued and class_num >= 6 and not is_existing_class_7:
            caution_paid = any(
                float(payment_breakup_sum(payment).get("caution_money", 0) or 0) > 0
                for payment in payments
                if str(payment.get("status") or "success").lower() == "success"
            )
            if not caution_paid:
                caution = 1000
                total += caution
    except Exception:
        pass

    concession = await db.concessions.find_one({"student_id": student_id}, {"_id": 0})
    concession_amount = 0.0
    concession_percent = 0.0
    concession_meta = None
    if concession:
        if concession.get("percent") is not None:
            concession_percent = float(concession.get("percent") or 0)
            concession_base = tuition_total 
            concession_amount = round((concession_base * concession_percent) / 100.0, 2)
        else:
            concession_amount = float(concession.get("amount", 0) or 0)

    sum_items = {
        "admission_fee": float(admission),
        "annual_fee": float(annual),
        "tuition_fee": float(tuition_total),
        "bus_fee": float(bus_fee_total),
        "late_fee": float(late_fee),
        "caution_money": float(caution),
    }
    subs_items = {}
    if concession_amount:
        subs_items["concession"] = float(concession_amount)
        concession_meta = {
            "percent": float(concession_percent or 0),
            "reason": concession.get("reason") if concession else None,
            "applied_by": concession.get("applied_by") if concession else None,
            "applied_at": concession.get("applied_at") if concession else None,
        }

    total_fee = round(sum(sum_items.values()) - sum(subs_items.values()), 2)

    return {
        "total_fee": total_fee,
        "tuition_fee": tuition_total,
        "bus_fee": bus_fee_total,
        "annual_fee": annual,
        "admission_fee": admission,
        "late_fee": late_fee,
        "caution_money": caution,
        "concession": concession_amount,
        "concession_percent": concession_percent or None,
        "concession_reason": concession.get("reason") if concession else None,
        "breakup": {
            "sum": sum_items,
            "subs": subs_items,
            "total": total_fee,
            "meta": {
                "due_months": [month_key(month) for month in due_month_list],
                "selected_months": [month_key(month) for month in selected_due_month_list],
                "monthly_components": [
                    {
                        "month": month_key(month),
                        "tuition_fee": float(tuition if month_key(month) in tuition_due_keys else 0),
                        "bus_fee": float(bus_fee if month_key(month) in bus_due_keys else 0),
                        "late_fee": calculate_late_fee([month], fee_now),
                    }
                    for month in selected_due_month_list
                ],
                "bus_fee_start_month": month_key(configured_bus_start) if bus_opted == "yes" and distance > 0 else None,
                "bus_fee_effective_from": month_key(bus_fee_effective_from) if bus_fee_effective_from else None,
                "period": {
                    "from": month_key(selected_due_month_list[0]) if selected_due_month_list else month_key(base_due_month),
                    "to": month_key(selected_due_month_list[-1]) if selected_due_month_list else month_key(current_month),
                },
                **({"concession": concession_meta} if concession_meta else {}),
            },
        },
    }

async def month_has_pending_fee(student: dict, student_id: str, month_value: str, allow_future_months: bool = False) -> bool:
    normalized_month = normalize_month_key(month_value)
    if not normalized_month:
        return False
    fee = await build_fee_breakup(student, student_id, [normalized_month], allow_future_months=allow_future_months)
    return float(fee.get("total_fee") or 0) > 0


@app.post("/api/fees/calculate")
async def calculate_fee(student: dict):

    student_id = student.get("id") or student.get("_id")
    if not student_id:
        raise HTTPException(status_code=400, detail="Missing student id")

    student_doc = await db.students.find_one(active_student_query({"id": student_id}), {"_id": 0})
    if not student_doc:
        raise HTTPException(status_code=404, detail="Student not found")

    include_paid_summary = parse_bool(student.get("include_paid_summary"))

    # -------- Check existing payment (current month) --------
    current_month = month_key(datetime.now(timezone.utc))
    payment = await db.payments.find_one(
        active_payment_query({"student_id": student_id, **payment_month_match_query(current_month)}),
        {"_id": 0},
    )

    allow_future = parse_bool(student.get("allow_future_months"))
    fee_breakup = await build_fee_breakup(student_doc, student_id, student.get("selected_months"), allow_future_months=allow_future)
    if include_paid_summary:
        fee_breakup["paid_summary"] = await build_paid_fee_summary(student_doc, student_id)

    # If current month is paid and there are no other dues, return the paid snapshot format.
    # If arrears exist, return computed dues so pending fee remains accurate.
    if payment and float(fee_breakup.get("total_fee") or 0) <= 0:
        if isinstance(payment.get("paid_at"), datetime):
            payment["paid_at"] = payment["paid_at"].isoformat()

        breakup = payment.get("breakup") or {}
        sum_items = breakup.get("sum") or {}
        subs_items = breakup.get("subs") or {}
        meta = breakup.get("meta") or {}
        concession_meta = meta.get("concession") or {}

        response = {
            "message": "Payment already exists",
            "payment": payment,
            "total_fee": 0,
            "tuition_fee": float(sum_items.get("tuition_fee", 0)),
            "bus_fee": float(sum_items.get("bus_fee", 0)),
            "annual_fee": float(sum_items.get("annual_fee", 0)),
            "admission_fee": float(sum_items.get("admission_fee", 0)),
            "late_fee": float(sum_items.get("late_fee", 0)),
            "caution_money": float(sum_items.get("caution_money", 0)),
            "concession": float(subs_items.get("concession", 0)),
            "concession_percent": concession_meta.get("percent") if concession_meta else None,
            "concession_reason": concession_meta.get("reason") if concession_meta else None,
            "breakup": breakup,
        }
        if include_paid_summary:
            response["paid_summary"] = fee_breakup.get("paid_summary")
        return response

    return fee_breakup
    
async def calculate_concession(student):
    # fetch data from concessions collection
    concession = 0
    concession_data = await db.concessions.find({'student_id':student.get('id')}).to_list(100)

    # apply discount in fees portion 


    return concession
