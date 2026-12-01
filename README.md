# Zdravotný záznam FastAPI backend

This repository contains the FastAPI service used for doctor patient CRUD.
It is included in the Angular application as a Git submodule; its code and
commit history are maintained separately.

## Local development

From this directory, create the Python environment, install dependencies, and
create the local environment file:

```powershell
py -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
Copy-Item .env.example .env
```

Configure Google Application Default Credentials for an account with access to
the `zdravotny-25799` Firestore project:

```powershell
gcloud auth application-default login
gcloud auth application-default set-quota-project zdravotny-25799
```

Run the API from this directory:

```powershell
uvicorn app.main:app --reload
```

When developing from the parent Angular repository, run the command from its
root instead:

```powershell
uvicorn app.main:app --reload --app-dir submodules\submoduleZdravotnyZaznam
```

The Angular development server runs separately with `npm start` in the parent
repository. The API health check and interactive documentation are available at
<http://localhost:8000/health> and <http://localhost:8000/docs>.

Protected patient endpoints require a Firebase ID token from an approved
account. Keep `.env`, credentials, and tokens out of Git and do not share them.