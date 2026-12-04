# AI Lead Management & Qualification System

A production-style backend and AI engineering system designed to ingest, validate, store, analyze, score, and route incoming sales leads using FastAPI, PostgreSQL, local LLMs (Ollama), and workflow automation (n8n).

## Project Objective

The system will end-to-end:

- Receive leads from websites, REST APIs, and webhooks.
- Validate and normalize incoming lead payloads.
- Persist lead records and qualification results in PostgreSQL.
- Use a local LLM (Ollama) to understand lead requirements and extract structured context from unstructured messages.
- Compute deterministic qualification scores in Python and classify leads as **Hot**, **Warm**, or **Cold**.
- Trigger automated workflows via **n8n** for email responses and sales team notifications.
- Expose clean REST APIs for managing leads and qualification state.

## Planned Technology Stack

| Layer | Technology |
| --- | --- |
| Language | Python 3.13 |
| Web Framework | FastAPI + Uvicorn |
| Validation & Settings | Pydantic & Pydantic Settings |
| Database & ORM | PostgreSQL & SQLAlchemy |
| Local LLM Inference | Ollama |
| Workflow Automation | n8n |
| Testing | Pytest |
| Containerization | Docker |
| Version Control | Git & GitHub |
| Deployment | Render (or compatible cloud host) |

## Initial Project Structure

```text
Project 1/
├── app/
│   ├── api/        # HTTP route handlers and API endpoints
│   ├── core/       # Application configuration, settings, and logging
│   ├── schemas/    # Pydantic request/response and LLM output schemas
│   ├── services/   # Business logic, lead scoring, LLM & n8n integrations
│   └── db/         # Database connection, session management, and ORM models
├── tests/          # Automated unit and integration tests (Pytest)
├── .venv/          # Local Python virtual environment (ignored by Git)
├── .gitignore      # Git exclusion rules
├── requirements.txt# Pinned Python dependencies
└── README.md       # Project documentation
```

## Development Roadmap

1. **Project Setup & Environment** *(Current)*: Create project directory, virtual environment, initial dependencies, `.gitignore`, `README.md`, and Git initialization.
2. **Core Configuration & FastAPI Foundation**: Configure typed settings with `pydantic-settings`, FastAPI app skeleton, and health check endpoint.
3. **Lead Submission API**: Build lead ingestion endpoint (`POST /api/v1/leads`) with Pydantic request/response validation.
4. **Database Integration**: Configure PostgreSQL, SQLAlchemy ORM models, database sessions, and migrations.
5. **Lead Management**: Implement `GET`, `GET` by ID, and `UPDATE` endpoints along with activity tracking.
6. **AI Qualification (LLM)**: Integrate local Ollama LLM, design prompts, and extract structured lead requirements.
7. **Qualification Engine**: Implement deterministic Python scoring rules and classify leads as Hot, Warm, or Cold.
8. **n8n Automation**: Trigger n8n workflows via webhooks for automated email replies, sales alerts, and follow-ups.
9. **Error Handling & Logging**: Add centralized exception handling, edge-case guards, and structured application logging.
10. **Testing**: Build a Pytest suite covering API endpoints, validation schemas, scoring rules, and integrations.
11. **Dockerization**: Package the application with `Dockerfile`, `docker-compose.yml`, and container environment configuration.
12. **Deployment & Portfolio Documentation**: Deploy the system to Render (or compatible host), finalize documentation, and record a demo.
