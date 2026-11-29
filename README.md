# LifeAdmin AI

### Less administration, more living.

LifeAdmin AI is an AI-powered personal administration assistant that helps users manage everyday responsibilities through natural-language conversations.

Instead of manually navigating different applications, users can simply tell LifeAdmin AI what they need. Its multi-agent architecture understands requests, coordinates specialized agents, prepares workflows, and manages actions with user approval.

## Features

- **AI-Powered Conversations:** Interact using natural language.
- **Multi-Agent Architecture:** Specialized Bill, Reminder, and Task Agents coordinated by a Supervisor Agent.
- **Bill Management:** Add, view, and manage bills, payment amounts, and due dates.
- **Smart Reminders:** Create and manage reminders linked to personal responsibilities.
- **Task Management:** Create, update, track, and complete personal tasks.
- **Workflow Management:** Coordinate multiple actions through structured workflows.
- **Approval-Based Execution:** Request user confirmation before protected actions.
- **Conversation History:** Maintain and manage previous conversations.
- **User Authentication:** Secure login and registration with user-level data isolation.
- **Voice Interaction:** Speech-to-text and text-to-speech functionality.
- **Persistent Storage:** Store application data locally using SQLite.
- **Workflow Recovery:** Track execution and support recovery from interrupted workflows.

## System Architecture

LifeAdmin AI follows a multi-agent architecture built around a central Supervisor Agent.

The Streamlit frontend communicates with the FastAPI backend. The Supervisor Agent interprets user requests and coordinates three specialized agents:

- **Bill Agent:** Manages bills and payment information.
- **Reminder Agent:** Manages reminders and schedules.
- **Task Agent:** Manages personal tasks.

The Workflow Engine coordinates actions, handles user approval, and manages execution. SQLite provides persistent local storage for application data.

## Technology Stack

| Technology | Purpose |
|---|---|
| Python | Core application development |
| Streamlit | Frontend interface |
| FastAPI | Backend API |
| Google Gemini 2.5 Flash | AI reasoning and language understanding |
| SQLite | Database and persistent storage |
| Uvicorn | Backend application server |
| Pytest | Automated testing |
| Git and GitHub | Version control |

### Security

- Scrypt-based password hashing.
- Signed session management.
- Authenticated API access.
- User-level data isolation.
- Protected workflow execution.

## Project Structure

```text
lifeadmin/
│
├── backend/
│   ├── agents/
│   │   ├── supervisor_agent.py
│   │   ├── bill_agent.py
│   │   ├── reminder_agent.py
│   │   └── task_agent.py
│   │
│   ├── auth/
│   ├── integrations/
│   ├── intent_detector.py
│   ├── workflow_service.py
│   ├── bill_store.py
│   ├── gemini_provider.py
│   ├── main.py
│   └── routes.py
│
├── frontend/
│   └── app.py
│
├── .gitignore
└── README.md
```

*The structure above is representative; actual files may vary.*

## Installation and Setup

### 1. Clone the repository

```bash
git clone YOUR_GITHUB_REPOSITORY_URL
cd lifeadmin
```

### 2. Create a virtual environment

```bash
python -m venv venv
```

Activate it on Windows:

```powershell
.\venv\Scripts\Activate.ps1
```

### 3. Install dependencies

Install the dependencies listed in the project's requirements files.

```bash
pip install -r backend/requirements.txt
```

If the frontend has a separate requirements file, install that as well.

### 4. Configure environment variables

Create a `.env` file inside the backend directory using the example configuration:

```powershell
Copy-Item backend/.env.example backend/.env
```

Configure the required AI API key and application security settings in the environment file.

Never commit your `.env` file or database credentials to GitHub.

### 5. Start the backend

```bash
cd backend
python -m uvicorn main:app --host 127.0.0.1 --port 8000
```

### 6. Start the frontend

Open another terminal from the project root:

```bash
streamlit run frontend/app.py
```

### 7. Open the application

- Frontend: http://127.0.0.1:8501
- Backend: http://127.0.0.1:8000
- API documentation: http://127.0.0.1:8000/docs

## Deployed Frontend & Backend Configuration (Streamlit Cloud)

Because Streamlit Cloud hosts only the `frontend/` UI (`frontend/app.py`), `http://127.0.0.1:8000` is unreachable from deployed Streamlit containers. Deploy the `backend/` FastAPI service to a public HTTPS host and wire both sides:

1. **Frontend (`LIFEADMIN_API_URL`)** — Set in environment variables or Streamlit Cloud **App Settings -> Secrets** (see `frontend/.streamlit/secrets.toml.example`):
   ```toml
   LIFEADMIN_ENV = "production"
   LIFEADMIN_API_URL = "https://your-fastapi-backend.example.com"
   ```
   - `http://127.0.0.1:8000` is used **only** as a local development fallback.
   - Deployed environments require a valid public `https://...` URL and show a clear configuration error instead of silently falling back to `localhost`.

2. **Backend FastAPI CORS** — In your backend deployment environment (`backend/.env` / host env vars), allow your deployed Streamlit domain:
   ```env
   APP_ENV=production
   REQUIRE_HTTPS=true
   AUTH_SECRET_KEY=<strong-random-32+-char-secret>
   CORS_ALLOW_ORIGINS=https://your-app.streamlit.app
   ```
   (Optionally set `CORS_ALLOW_ORIGIN_REGEX=https://.*\\.streamlit\\.app` or `STREAMLIT_APP_URL=https://your-app.streamlit.app`.)

## Example User Requests

```text
Add my electricity bill for ₹1,650,
due on December 22, 2026.

Remind me three days before my
electricity bill is due.

Create a task to renew my driving
licence next week.

Show all my upcoming bills,
pending tasks, and reminders.

Which of my bills is due first?
```

## Testing

LifeAdmin AI includes automated backend tests and browser-based end-to-end testing.

Reported regression test result from the latest verified run:

**31 test suites passed, 0 failed.**

Tests cover areas including:

- Authentication and user isolation.
- Manual bill management.
- Intent detection.
- Reminder and task workflows.
- Approval and execution.
- Voice functionality.
- Conversation handling.
- Workflow recovery.

## Project Scope

The current project focuses on a local MVP with:

- Natural-language personal administration.
- Multi-agent coordination.
- Local data persistence.
- Approval-controlled workflows.
- Secure multi-user access.

Live external API integrations and external notification delivery are outside the current MVP scope.

## Future Improvements

- Improved natural-language understanding.
- More robust multi-agent coordination.
- Better contextual follow-up handling.
- Enhanced workflow reliability.
- Improved user experience.

## Project Goal

**LifeAdmin AI aims to reduce the mental effort of managing everyday responsibilities by turning simple conversations into organized, actionable workflows.**

### Less administration, more living.
