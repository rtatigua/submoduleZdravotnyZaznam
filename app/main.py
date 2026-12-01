from __future__ import annotations

import os
from contextlib import asynccontextmanager
from datetime import date
from typing import Annotated, Literal
from uuid import uuid4

import firebase_admin
from fastapi import Depends, FastAPI, HTTPException, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from firebase_admin import auth
from google.cloud import firestore
from pydantic import BaseModel, ConfigDict, Field, field_validator
from dotenv import load_dotenv

load_dotenv(os.path.join(os.path.dirname(__file__), "..", ".env"))


class MedicalRecord(BaseModel):
    datumVysetrenia: date
    popisVysetrenia: str
    typVysetrenia: str
    klasifikacia: str


class PatientWrite(BaseModel):
    model_config = ConfigDict(extra="forbid")

    meno: str = Field(min_length=1, max_length=120)
    datumNarodenia: date
    pohlavie: Literal["muž", "žena", "iné"]
    rodneCislo: str = Field(min_length=1, max_length=20)
    poistovna: str = Field(max_length=120)
    zdravotnaKarta: list[MedicalRecord]
    liek: list[str]
    zoznamObjednani: list[date]
    telCislo: str = Field(min_length=1, max_length=30)

    @field_validator("meno", "rodneCislo", "telCislo", mode="before")
    @classmethod
    def trim_required_text(cls, value: object) -> object:
        return value.strip() if isinstance(value, str) else value

    @field_validator("poistovna", mode="before")
    @classmethod
    def trim_insurer(cls, value: object) -> object:
        return value.strip() if isinstance(value, str) else value


class Patient(PatientWrite):
    id: str
    patientUid: str | None = None


def _allowed_emails() -> set[str]:
    return {
        email.strip().casefold()
        for email in os.getenv("ALLOWED_USER_EMAILS", "").split(",")
        if email.strip()
    }


@asynccontextmanager
async def lifespan(app: FastAPI):
    project_id = os.getenv("FIREBASE_PROJECT_ID")
    if not project_id:
        raise RuntimeError("FIREBASE_PROJECT_ID must be configured.")
    if not _allowed_emails():
        raise RuntimeError("ALLOWED_USER_EMAILS must contain at least one approved account.")

    firebase_app = firebase_admin.initialize_app(options={"projectId": project_id})
    app.state.firestore = firestore.Client(project=project_id)
    try:
        yield
    finally:
        app.state.firestore.close()
        firebase_admin.delete_app(firebase_app)


app = FastAPI(title="Zdravotný záznam API", version="1.0.0", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        origin.strip()
        for origin in os.getenv("CORS_ORIGINS", "http://localhost:4200").split(",")
        if origin.strip()
    ],
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "DELETE"],
    allow_headers=["Authorization", "Content-Type"],
)

bearer_scheme = HTTPBearer(
    auto_error=False,
    description=(
        "Paste the complete Firebase ID token for the approved doctor account, without the "
        "`Bearer ` prefix. Sign in at http://localhost:4200, then run this in the browser "
        "developer console to copy the full token without displaying it: "
        "`const entry = Object.entries(localStorage).find(([key]) => "
        "key.startsWith('firebase:authUser:')); "
        "if (!entry) throw new Error('No Firebase login found in local storage.'); "
        "copy(JSON.parse(entry[1]).stsTokenManager.accessToken)`. "
        "Never share the token."
    ),
)


def require_approved_user(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)],
) -> dict:
    if credentials is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    try:
        claims = auth.verify_id_token(credentials.credentials, check_revoked=True)
    except (
        ValueError,
        auth.InvalidIdTokenError,
        auth.ExpiredIdTokenError,
        auth.RevokedIdTokenError,
        auth.UserDisabledError,
        auth.UserNotFoundError,
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired authentication token.",
            headers={"WWW-Authenticate": "Bearer"},
        ) from None

    email = claims.get("email", "")
    if not isinstance(email, str) or email.casefold() not in _allowed_emails():
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Account is not approved.")
    return claims


def _patient_collection(request: Request):
    return request.app.state.firestore.collection("pacienti")


def _read_patient(snapshot) -> Patient:
    return Patient(id=snapshot.id, **snapshot.to_dict())


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/api/pacienti", response_model=list[Patient])
def list_patients(
    request: Request,
    _: Annotated[dict, Depends(require_approved_user)],
) -> list[Patient]:
    snapshots = _patient_collection(request).order_by("meno").stream()
    return [_read_patient(snapshot) for snapshot in snapshots]


@app.post("/api/pacienti", response_model=Patient, status_code=status.HTTP_201_CREATED)
def create_patient(
    patient: PatientWrite,
    request: Request,
    _: Annotated[dict, Depends(require_approved_user)],
) -> Patient:
    collection = _patient_collection(request)
    document = collection.document(uuid4().hex)

    @firestore.transactional
    def create_in_transaction(transaction):
        duplicate = next(
            transaction.get(collection.where("rodneCislo", "==", patient.rodneCislo).limit(1)),
            None,
        )
        if duplicate is not None:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Patient already exists.")
        transaction.create(document, patient.model_dump(mode="json"))

    create_in_transaction(request.app.state.firestore.transaction())
    document_id = document.id
    return Patient(id=document_id, **patient.model_dump())


@app.put("/api/pacienti/{patient_id}", response_model=Patient)
def update_patient(
    patient_id: str,
    patient: PatientWrite,
    request: Request,
    _: Annotated[dict, Depends(require_approved_user)],
) -> Patient:
    collection = _patient_collection(request)
    document = collection.document(patient_id)
    linked_patient_uid: str | None = None

    @firestore.transactional
    def update_in_transaction(transaction):
        nonlocal linked_patient_uid
        current = transaction.get(document)
        if not current.exists:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Patient not found.")
        linked_patient_uid = current.get("patientUid")
        duplicate = next(
            (
                snapshot
                for snapshot in transaction.get(
                    collection.where("rodneCislo", "==", patient.rodneCislo).limit(1)
                )
                if snapshot.id != patient_id
            ),
            None,
        )
        if duplicate is not None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="National ID already belongs to another patient.",
            )
        patient_data = patient.model_dump(mode="json")
        if current.get("patientUid"):
            patient_data["patientUid"] = current.get("patientUid")
        transaction.set(document, patient_data)

    update_in_transaction(request.app.state.firestore.transaction())
    return Patient(
        id=patient_id,
        patientUid=linked_patient_uid,
        **patient.model_dump(),
    )


@app.delete("/api/pacienti/{patient_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_patient(
    patient_id: str,
    request: Request,
    _: Annotated[dict, Depends(require_approved_user)],
) -> None:
    document = _patient_collection(request).document(patient_id)

    @firestore.transactional
    def delete_in_transaction(transaction):
        current = transaction.get(document)
        if not current.exists:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Patient not found.")
        transaction.delete(document)

    delete_in_transaction(request.app.state.firestore.transaction())
