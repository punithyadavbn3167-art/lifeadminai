\# LifeAdmin AI



\### Less administration, more living.



LifeAdmin AI is an AI-powered personal administration assistant designed to simplify everyday responsibilities through natural-language conversations.



Instead of navigating multiple screens to manage bills, reminders, and tasks, users can simply tell LifeAdmin AI what they need. The system interprets their requests, identifies the appropriate action, coordinates specialized agents, and manages workflows with user approval where required.



\---



\## 1. Project Overview



LifeAdmin AI is a chat-first personal assistant built around a multi-agent architecture.



Its primary goal is to make personal administration easier by bringing everyday activities into one place.



Users can:



\- Manage personal bills.

\- Check upcoming and overdue payments.

\- Create and manage reminders.

\- Organize tasks and workflows.

\- Interact using natural language.

\- Review and approve proposed actions.

\- Access previous conversations.

\- Manage their preferences.



The system is designed with persistent storage, secure user authentication, and controlled workflow execution.



\## 2. Key Features



\### AI-powered conversational interface



\- Understands natural-language requests.

\- Detects user intent.

\- Handles ambiguous requests by asking clarification questions.

\- Supports contextual follow-up messages.

\- Maintains conversation history.



\### Personal bill management



\- Manually add bills.

\- Save bill details in the local database.

\- Retrieve saved bills.

\- Check upcoming bills.

\- Identify overdue bills.

\- Calculate pending bill totals.

\- Retrieve category-specific bill information.



\### Smart reminders



\- Create reminders for personal responsibilities.

\- Set reminders using natural-language instructions.

\- Link reminders to saved bills where supported.

\- Modify and manage reminder workflows.

\- Persist reminder information.



\### Task and workflow management



\- Convert user requests into structured workflows.

\- Coordinate specialized agents.

\- Support workflow approval and rejection.

\- Track task execution.

\- Maintain workflow history and execution records.

\- Support retry and crash-recovery mechanisms.



\### Secure user accounts



\- User registration and login.

\- Password hashing.

\- Signed session management.

\- Protected backend endpoints.

\- User-specific data isolation.



\### Voice interaction



\- Voice transcription and text-to-speech capabilities are implemented using the configured Gemini voice provider.

\- Voice functionality depends on the configured provider and is not currently an offline capability.



\## 3. Architecture



LifeAdmin AI follows a modular, multi-agent architecture.



```text

&#x20;                 USER

&#x20;                   |

&#x20;                   v

&#x20;         STREAMLIT FRONTEND

&#x20;                   |

&#x20;                   v

&#x20;             FASTAPI API

&#x20;                   |

&#x20;                   v

&#x20;          SUPERVISOR AGENT

&#x20;                   |

&#x20;         +---------+---------+

&#x20;         |         |         |

&#x20;         v         v         v

&#x20;      BILL      REMINDER    TASK

&#x20;      AGENT      AGENT      AGENT

&#x20;         |         |         |

&#x20;         +---------+---------+

&#x20;                   |

&#x20;                   v

&#x20;            WORKFLOW ENGINE

&#x20;                   |

&#x20;                   v

&#x20;          APPROVAL / EXECUTION

&#x20;                   |

&#x20;                   v

&#x20;             SQLITE DATABASE

```



\### Architecture components



| Component | Responsibility |

|---|---|

| Streamlit | User interface |

| FastAPI | Backend API |

| Supervisor Agent | Request coordination |

| Intent Detector | User intent identification |

| Bill Agent | Bill management |

| Reminder Scheduler | Reminder scheduling |

| Workflow Service | Workflow execution and management |

| Authentication | Secure access and user isolation |

| SQLite | Persistent local storage |

| Gemini Provider | Configured AI and voice capabilities |



\## 4. Technology Stack



| Technology | Purpose |

|---|---|

| Python | Core development |

| Streamlit | Frontend |

| FastAPI | Backend framework |

| Uvicorn | Backend server |

| SQLite | Database |

| Google Gemini | AI and voice provider |

| Pydantic | Data validation |

| HTTPX | HTTP client |

| ItsDangerous | Signed session handling |

| Cryptography | Encryption utilities |

| Pytest / Python tests | Testing |



\## 5. Project Structure



```text

lifeadmin/

│

├── backend/

│   ├── agents/

│   │   ├── bill\_agent.py

│   │   ├── bill\_store.py

│   │   ├── intent\_detector.py

│   │   ├── reminder\_scheduler.py

│   │   ├── supervisor.py

│   │   ├── workflow.py

│   │   ├── workflow\_service.py

│   │   └── workflow\_store.py

│   │

│   ├── auth/

│   │   ├── config.py

│   │   ├── dependencies.py

│   │   ├── routes.py

│   │   ├── security.py

│   │   └── store.py

│   │

│   ├── integrations/

│   │   ├── gemini\_provider.py

│   │   └── gemini\_voice\_provider.py

│   │

│   ├── voice/

│   ├── web\_chat/

│   ├── whatsapp/

│   └── main.py

│

├── frontend/

│   ├── app.py

│   ├── api\_client.py

│   ├── components/

│   ├── assets/

│   ├── styles/

│   └── requirements.txt

│

├── .gitignore

└── README.md

```



\## 6. Installation and Setup



\### Prerequisites



\- Python 3.10 or later.

\- pip.

\- Git.

\- Windows, Linux, or macOS.



\### Step 1: Clone the repository



```bash

git clone https://github.com/punithyadavbn3167-art/lifeadminai.git

cd lifeadminai

```



\### Step 2: Create a virtual environment



Windows PowerShell:



```powershell

python -m venv .venv

.venv\\Scripts\\Activate.ps1

```



\### Step 3: Install dependencies



Install the backend dependencies listed in the backend dependency file, if provided.



Install frontend dependencies:



```bash

pip install -r frontend/requirements.txt

```



\### Step 4: Configure environment variables



Copy the example environment file:



```powershell

Copy-Item backend/.env.example backend/.env

```



Configure the required values in `backend/.env`.



Never commit your actual `.env` file or API credentials.



\### Step 5: Start the backend



Open a PowerShell terminal:



```powershell

cd backend

python -m uvicorn main:app --host 127.0.0.1 --port 8000

```



Backend URL:



\[http://127.0.0.1:8000](http://127.0.0.1:8000)



API documentation:



\[http://127.0.0.1:8000/docs](http://127.0.0.1:8000/docs)



\### Step 6: Start the frontend



Open another PowerShell terminal from the project root:



```powershell

streamlit run frontend/app.py

```



Frontend URL:



\[http://127.0.0.1:8501](http://127.0.0.1:8501)



\## 7. Example User Requests



Users can interact with LifeAdmin AI using everyday language.



\*\*Bill management\*\*



\- "Add my electricity bill of ₹1,650 due on December 22."

\- "Show me my upcoming bills."

\- "Which of my bills is due first?"

\- "What is the total amount of my pending bills?"



\*\*Reminders\*\*



\- "Remind me three days before my electricity bill is due."

\- "Remind me tomorrow at 9 AM to call my bank."



\*\*Tasks\*\*



\- "Create a task to renew my vehicle insurance."

\- "Show me my pending tasks."



\*\*Ambiguous requests\*\*



\- "I think my electricity bill is coming soon."



LifeAdmin AI should ask what action the user wants instead of automatically creating a bill or reminder.



\## 8. Testing



The project includes regression tests covering:



\- Authentication and user isolation.

\- Manual bill creation.

\- Local bill queries.

\- Ambiguous intent handling.

\- Reminder scheduling.

\- Workflow approvals.

\- Task execution and retry.

\- Crash recovery.

\- Voice provider behavior.

\- Web interface workflows.



The latest reported regression run completed with \*\*31/31 backend test suites passing\*\*.



Run the available test suite from the backend directory using the project's test runner or individual test scripts.



\## 9. Security



Security measures implemented include:



\- Password hashing using `hashlib.scrypt`.

\- Signed session handling.

\- Protected API routes.

\- User-level data isolation.

\- Persistent session management.

\- Environment-based secret configuration.

\- Local database storage.



Production deployment requires separate security and operational review.



\## 10. Project Scope



LifeAdmin AI focuses on a local personal-administration MVP.



The current project scope prioritizes:



\- Local bill management.

\- Personal reminders.

\- Task and workflow coordination.

\- Conversational interaction.

\- Authentication and data isolation.

\- Persistent local storage.

\- Testing and recovery mechanisms.



External API integrations, live external updates, and public deployment are not requirements for this MVP.



\## 11. Current Development Status



LifeAdmin AI has completed its core local MVP implementation and has passed the latest reported backend regression suite.



The project has also undergone browser-based end-to-end testing for important conversational, bill-management, and authentication workflows.



Some capabilities depend on configured AI providers. In particular, Gemini-based AI and voice functionality should not be described as fully offline.



\## 12. Future Possibilities



Potential future directions, outside the current MVP scope, include:



\- Fully local AI inference.

\- Offline voice processing.

\- More advanced personal workflow intelligence.

\- Additional specialized agents.

\- Improved conversational personalization.



These are possibilities, not claims about currently implemented functionality.



\---



\## Project Philosophy



\*\*LifeAdmin AI — Less administration, more living.\*\*



A personal assistant should do more than answer questions. It should understand responsibilities, organize information, coordinate actions, and keep users in control.



Built to make everyday life easier, one conversation at a time.

