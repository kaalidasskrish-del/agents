"""Tests for SyntheticDataAgent covering all Test Data Agent requirements."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from agents.base_agent import AgentStatus
from agents.synthetic_data_agent import (
    SyntheticDataAgent,
    mask_sensitive_value,
    schema_from_profile_report,
)


USER_ORDERS_SCHEMA = {
    "orders": {
        "fields": {
            "order_id": {"type": "string", "primary_key": True, "prefix": "O", "nullable": False},
            "user_id": {"type": "string", "foreign_key": "users.user_id", "nullable": False},
            "amount": {"type": "float", "min": 0.0, "max": 9999.99},
            "status": {"type": "string", "enum": ["pending", "paid", "shipped"]},
        }
    },
    "users": {
        "fields": {
            "user_id": {"type": "string", "primary_key": True, "prefix": "U", "nullable": False},
            "name": {"type": "string", "max_length": 255, "pii": "name"},
            "email": {"type": "string", "format": "email", "pii": "email"},
            "phone": {"type": "string", "format": "phone", "pii": "phone"},
            "card": {"type": "string", "format": "card", "pii": "card"},
            "age": {"type": "integer", "min": 18, "max": 120},
            "signupDate": {"type": "date"},
            "userType": {"type": "string", "enum": ["admin", "user"]},
            "isActive": {"type": "boolean"},
            "country": {"type": "string", "enum": ["US", "IN", "DE"]},
            "plan": {"type": "string", "enum": ["free", "pro", "enterprise"]},
        }
    },
}


def test_mask_sensitive_value_formats():
    assert mask_sensitive_value("John Doe", kind="name") == "J*** D**"
    assert mask_sensitive_value("john.doe@example.com", kind="email") == "j***@example.com"
    assert mask_sensitive_value("+1 415 555 2671", kind="phone") == "+1 *** *** 2671"
    assert mask_sensitive_value("4111 1111 1111 1111", kind="card") == "4111 **** **** 1111"
    assert mask_sensitive_value("123-45-6789", kind="ssn") == "***-**-6789"


def test_synthetic_agent_generates_all_categories_and_preserves_relationships():
    agent = SyntheticDataAgent(seed=42)
    result = agent.run({
        "schema": USER_ORDERS_SCHEMA,
        "record_count": 5,
        "mask_pii": True,
        "seed": 42,
    })

    assert result.status == AgentStatus.COMPLETED
    data = result.data

    # Topological order puts parent table 'users' before child table 'orders'
    assert data["generation_order"].index("users") < data["generation_order"].index("orders")

    # Valid data generated & referential integrity preserved
    users = data["valid_data"]["users"]["data"]
    orders = data["valid_data"]["orders"]["data"]
    assert len(users) == 5
    assert len(orders) == 5
    user_ids = {u["user_id"] for u in users}
    assert all(o["user_id"] in user_ids for o in orders)
    assert data["integrity_report"]["status"] == "PASSED"
    assert data["integrity_report"]["total_orphans"] == 0

    # PII masked in valid data
    assert all("*" in u["name"] for u in users)
    assert all("***@" in u["email"] for u in users)
    assert all("***" in u["phone"] for u in users)
    assert all("****" in u["card"] for u in users)

    # Invalid (negative) cases generated
    user_invalid_reasons = {item["reason"] for item in data["invalid_data"]["users"]}
    assert "malformed_email" in user_invalid_reasons
    assert "invalid_date_format" in user_invalid_reasons
    assert "negative_value" in user_invalid_reasons
    assert "null_not_allowed" in user_invalid_reasons

    # Boundary cases generated
    age_boundaries = {
        item["value"] for item in data["boundary_data"]["users"] if item["field"] == "age"
    }
    assert {17, 18, 120}.issubset(age_boundaries)
    name_boundary_labels = {
        item["boundary"] for item in data["boundary_data"]["users"] if item["field"] == "name"
    }
    assert {"empty_string", "single_char", "max_length", "over_max_length"}.issubset(name_boundary_labels)

    # Combinational data: 2 * 2 * 3 * 3 = 36 sets
    assert len(data["combinational_data"]["users"]) == 36


def test_deterministic_with_same_seed():
    agent = SyntheticDataAgent()
    r1 = agent.run({"schema": USER_ORDERS_SCHEMA, "record_count": 3, "seed": 7})
    r2 = agent.run({"schema": USER_ORDERS_SCHEMA, "record_count": 3, "seed": 7})
    assert r1.data["valid_data"] == r2.data["valid_data"]


def test_schema_from_profile_report():
    profile_report = {
        "table_profiles": {
            "USERS": {
                "primary_index": {"columns": ["user_id"]},
                "pii_fields": [{"name": "email", "pii_type": "EMAIL"}],
                "fields": [
                    {"name": "user_id", "type": "VARCHAR", "nullable": False, "max_length": 20},
                    {"name": "email", "type": "VARCHAR", "nullable": True, "max_length": 100},
                ],
            },
            "ORDERS": {
                "primary_index": {"columns": ["order_id"]},
                "pii_fields": [],
                "fields": [
                    {"name": "order_id", "type": "VARCHAR", "nullable": False},
                    {"name": "user_id", "type": "VARCHAR", "nullable": False},
                    {"name": "amount", "type": "DECIMAL", "nullable": False},
                ],
            },
        },
        "relationships": [
            {
                "from_table": "USERS",
                "from_column": "user_id",
                "to_table": "ORDERS",
                "to_column": "user_id",
            }
        ],
    }

    converted = schema_from_profile_report(profile_report)
    assert converted["ORDERS"]["fields"]["user_id"]["foreign_key"] == "USERS.user_id"
    assert converted["USERS"]["fields"]["email"]["pii"] is True

    res = SyntheticDataAgent(seed=1).run({"profile_report": profile_report, "record_count": 4})
    assert res.status == AgentStatus.COMPLETED
    assert res.data["integrity_report"]["status"] == "PASSED"


def test_missing_schema_fails_cleanly():
    res = SyntheticDataAgent().run({})
    assert res.status == AgentStatus.FAILED
    assert res.errors


def test_mask_pii_false_keeps_unmasked_synthetic_values():
    res = SyntheticDataAgent(seed=1).run({
        "schema": USER_ORDERS_SCHEMA,
        "record_count": 2,
        "mask_pii": False,
    })
    assert res.status == AgentStatus.COMPLETED
    u = res.data["valid_data"]["users"]["data"][0]
    assert "*" not in u["email"]
    assert "@" in u["email"]
