from __future__ import annotations

import httpx
import pytest
from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse

from api_agent import (
    ApiAgentRunRequest,
    ApiFlowStep,
    ApiTestCase,
    ApiTestingAgent,
    AuthConfig,
    BusinessRule,
    EnvironmentConfig,
    HeaderRule,
    TestGoals,
    parse_openapi_spec,
    plan_test_cases,
    validate_against_schema,
)

USERS_OPENAPI_YAML = """
openapi: 3.0.3
info:
  title: Users Demo API
  version: 1.2.0
servers:
  - url: https://api.example.test
components:
  securitySchemes:
    ApiKeyAuth:
      type: apiKey
      in: header
      name: X-API-Key
  schemas:
    UserCreate:
      type: object
      required: [name, email]
      properties:
        name:
          type: string
          minLength: 2
        email:
          type: string
          format: email
    User:
      type: object
      required: [id, name, email, balance]
      properties:
        id:
          type: string
        name:
          type: string
        email:
          type: string
          format: email
        balance:
          type: integer
          minimum: 0
security:
  - ApiKeyAuth: []
paths:
  /users:
    post:
      summary: Create user
      requestBody:
        required: true
        content:
          application/json:
            schema:
              $ref: '#/components/schemas/UserCreate'
      responses:
        '201':
          description: Created
          content:
            application/json:
              schema:
                $ref: '#/components/schemas/User'
  /users/{id}:
    get:
      summary: Get user
      parameters:
        - name: id
          in: path
          required: true
          schema:
            type: string
      responses:
        '200':
          description: OK
          content:
            application/json:
              schema:
                $ref: '#/components/schemas/User'
    put:
      summary: Update user
      parameters:
        - name: id
          in: path
          required: true
          schema:
            type: string
      requestBody:
        required: true
        content:
          application/json:
            schema:
              $ref: '#/components/schemas/UserCreate'
      responses:
        '200':
          description: OK
          content:
            application/json:
              schema:
                $ref: '#/components/schemas/User'
    delete:
      summary: Delete user
      parameters:
        - name: id
          in: path
          required: true
          schema:
            type: string
      responses:
        '204':
          description: Deleted
"""


def _build_users_app(*, expected_api_key: str = "secret-123") -> FastAPI:
    app = FastAPI()
    store: dict[str, dict] = {}
    seq = {"n": 0}

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Cache-Control"] = "no-store"
        return response

    def check_auth(x_api_key: str | None) -> None:
        if x_api_key != expected_api_key:
            raise HTTPException(status_code=401, detail="Unauthorized")

    @app.post("/users", status_code=201)
    async def create_user(request: Request, x_api_key: str | None = Header(default=None)):
        check_auth(x_api_key)
        payload = await request.json()
        if not isinstance(payload, dict) or not payload.get("name") or not payload.get("email"):
            return JSONResponse(status_code=422, content={"detail": "name and email required"})
        seq["n"] += 1
        uid = f"u-{seq['n']}"
        record = {"id": uid, "name": payload["name"], "email": payload["email"], "balance": 100}
        store[uid] = record
        return record

    @app.get("/users/{user_id}")
    async def get_user(user_id: str, x_api_key: str | None = Header(default=None)):
        check_auth(x_api_key)
        if user_id not in store:
            raise HTTPException(status_code=404, detail="Not found")
        return store[user_id]

    @app.put("/users/{user_id}")
    async def update_user(user_id: str, request: Request, x_api_key: str | None = Header(default=None)):
        check_auth(x_api_key)
        if user_id not in store:
            raise HTTPException(status_code=404, detail="Not found")
        payload = await request.json()
        if not isinstance(payload, dict) or not payload.get("name") or not payload.get("email"):
            return JSONResponse(status_code=422, content={"detail": "name and email required"})
        store[user_id]["name"] = payload["name"]
        store[user_id]["email"] = payload["email"]
        return store[user_id]

    @app.delete("/users/{user_id}", status_code=204)
    async def delete_user(user_id: str, x_api_key: str | None = Header(default=None)):
        check_auth(x_api_key)
        if user_id not in store:
            raise HTTPException(status_code=404, detail="Not found")
        del store[user_id]
        return JSONResponse(status_code=204, content=None)

    return app


def test_parse_openapi_yaml_and_refs() -> None:
    spec = parse_openapi_spec(USERS_OPENAPI_YAML)
    assert spec.title == "Users Demo API"
    assert spec.version == "1.2.0"
    assert "ApiKeyAuth" in spec.security_schemes
    assert len(spec.operations) == 4
    post_op = next(op for op in spec.operations if op.method == "POST")
    assert post_op.request_body_schema is not None
    assert "email" in post_op.request_body_schema["properties"]
    assert post_op.responses["201"]["schema"]["required"] == ["id", "name", "email", "balance"]


def test_json_schema_validator_catches_errors() -> None:
    schema = {
        "type": "object",
        "required": ["id", "email", "score"],
        "properties": {
            "id": {"type": "string", "minLength": 2},
            "email": {"type": "string", "format": "email"},
            "score": {"type": "integer", "minimum": 0, "maximum": 100},
        },
    }
    assert validate_against_schema({"id": "u1", "email": "a@b.com", "score": 42}, schema) == []
    errs = validate_against_schema({"id": "u", "email": "not-an-email", "score": 150}, schema)
    assert len(errs) == 3
    missing_errs = validate_against_schema({"id": "u1"}, schema)
    assert len(missing_errs) == 2


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.mark.anyio
async def test_api_agent_end_to_end_crud_chain_auth_and_reports() -> None:
    app = _build_users_app(expected_api_key="top-secret-key")
    transport = httpx.ASGITransport(app=app)
    agent = ApiTestingAgent(transport=transport)

    request = ApiAgentRunRequest(
        openapi_spec=USERS_OPENAPI_YAML,
        environment=EnvironmentConfig(
            name="test",
            base_url="http://testserver",
        ),
        auth=AuthConfig(
            auth_type="api_key",
            api_key="top-secret-key",
            api_key_name="X-API-Key",
            api_key_in="header",
        ),
        goals=TestGoals(
            focus_areas=[
                "critical_paths",
                "edge_cases",
                "negative_tests",
                "security_headers",
                "crud_flows",
                "schema_validation",
                "business_rules",
                "auth",
            ],
            check_caching_headers=True,
            business_rules=[
                BusinessRule(
                    name="initial_balance_positive",
                    path="balance",
                    operator="gte",
                    expected=0,
                    method="POST",
                    endpoint_path="/users",
                )
            ],
            header_rules=[
                HeaderRule(name="x-content-type-options", kind="equals", expected="nosniff")
            ],
        ),
    )

    report = await agent.run(request)
    assert report.summary.all_passed is True
    assert report.summary.failed_cases == 0
    assert report.summary.iterations_run == 1

    # Verify CRUD chain ran all 5 steps: POST -> GET -> PUT -> GET -> DELETE
    crud_res = next(r for r in report.results if r.test_type == "crud_flow")
    assert [s.request.method for s in crud_res.step_results] == [
        "POST",
        "GET",
        "PUT",
        "GET",
        "DELETE",
    ]
    assert crud_res.step_results[0].extracted_vars["id"] == "u-1"
    # Verify secrets are redacted from captured request headers
    assert crud_res.step_results[0].request.headers["X-API-Key"] == "[REDACTED]"

    # Verify both machine-readable and human-readable reports
    assert "# API Testing Agent Report — PASS" in report.markdown_report
    assert "CRUD flow for /users" in report.markdown_report
    assert report.summary.total_assertions > 0


@pytest.mark.anyio
async def test_oauth2_client_credentials_flow_and_refresh() -> None:
    app = FastAPI()
    issued = {"count": 0}

    @app.post("/oauth/token")
    async def token(request: Request):
        issued["count"] += 1
        return {"access_token": f"tok-{issued['count']}", "expires_in": 3600}

    @app.get("/protected")
    async def protected(authorization: str | None = Header(default=None)):
        if authorization == "Bearer tok-2":
            return {"ok": True}
        # Force one token refresh on first call with tok-1
        raise HTTPException(status_code=401, detail="Expired token")

    transport = httpx.ASGITransport(app=app)
    agent = ApiTestingAgent(transport=transport)
    spec = {
        "openapi": "3.0.3",
        "info": {"title": "OAuth Demo", "version": "1.0.0"},
        "paths": {
            "/protected": {
                "get": {
                    "responses": {
                        "200": {
                            "description": "OK",
                            "content": {
                                "application/json": {
                                    "schema": {
                                        "type": "object",
                                        "required": ["ok"],
                                        "properties": {"ok": {"type": "boolean"}},
                                    }
                                }
                            },
                        }
                    }
                }
            }
        },
    }
    report = await agent.run(
        ApiAgentRunRequest(
            openapi_spec=spec,
            environment=EnvironmentConfig(name="oauth", base_url="http://testserver"),
            auth=AuthConfig(
                auth_type="oauth2_client_credentials",
                token_url="http://testserver/oauth/token",
                client_id="cid",
                client_secret="csec",
            ),
            goals=TestGoals(focus_areas=["critical_paths", "schema_validation"]),
        )
    )
    assert report.summary.all_passed is True
    assert issued["count"] == 2
    assert report.results[0].step_results[0].request.headers["Authorization"] == "[REDACTED]"


@pytest.mark.anyio
async def test_autonomous_tool_loop_refines_and_passes() -> None:
    app = FastAPI()

    @app.post("/items", status_code=201)
    async def create_item(request: Request):
        body = await request.json()
        if "sku" not in body:
            return JSONResponse(
                status_code=422,
                content={
                    "detail": [
                        {"type": "missing", "loc": ["body", "sku"], "msg": "Field required"}
                    ]
                },
            )
        return {"id": "item-1", "sku": body["sku"]}

    transport = httpx.ASGITransport(app=app)
    agent = ApiTestingAgent(transport=transport)

    # Custom flow initially omits 'sku' and expects 200 (server returns 422 missing sku, then 201).
    custom = ApiTestCase(
        case_id="LOOP-001",
        title="Self-refining item creation",
        test_type="positive",
        steps=[
            ApiFlowStep(
                step_id="create_item",
                name="POST /items",
                method="POST",
                path="/items",
                body={"name": "Widget"},
                expected_statuses=[200],
            )
        ],
    )
    spec = {
        "openapi": "3.0.3",
        "info": {"title": "Loop Demo", "version": "1.0.0"},
        "paths": {},
    }
    report = await agent.run(
        ApiAgentRunRequest(
            openapi_spec=spec,
            environment=EnvironmentConfig(name="loop", base_url="http://testserver"),
            goals=TestGoals(focus_areas=["critical_paths"], max_iterations=4),
            custom_flows=[custom],
        )
    )
    assert report.summary.all_passed is True
    assert report.summary.iterations_run == 3
    assert len(report.results[0].refinement_notes) == 2


def test_plan_test_cases_respects_focus_areas_and_filters() -> None:
    spec = parse_openapi_spec(USERS_OPENAPI_YAML)
    cases = plan_test_cases(
        spec,
        TestGoals(focus_areas=["crud_flows", "negative_tests"], include_paths=["/users"]),
        AuthConfig(auth_type="none"),
    )
    types = {c.test_type for c in cases}
    assert "crud_flow" in types
    assert "negative" in types
    assert "auth" not in types
