"""Live tests: the 4 evidence scenarios through the real agent with real Claude calls.

Only Claude is real. The MCP server is the real `mcp` object reached in-process, reading the
test-owned data in tests/live/data/ (escalations go to a temp file), so no running server is
needed. Each scenario runs the agent once; its tests compare the final state with
expected_outcomes.json by exact equality or substring only (no LLM judging).
E005 in tests/live/data/employees.json is on probation until 2027-01-03 (scenario 6).

Marked live: `uv run pytest` runs them with everything else; -m "not live" leaves them out
(the hooks and CI do), and -m live --no-cov runs only these.
"""

import json
from pathlib import Path
from typing import Any

import pytest
from mcp import Client

from claims_mcp.backend.repositories.json.json_employee_repository import JsonEmployeeRepository
from claims_mcp.backend.repositories.json.json_escalation_repository import (
    JsonEscalationRepository,
)
from claims_mcp.backend.repositories.json.json_policy_repository import JsonPolicyRepository
from claims_mcp.backend.services.eligibility_service import EligibilityService
from claims_mcp.backend.services.employee_service import EmployeeService
from claims_mcp.backend.services.escalation_service import EscalationService
from claims_mcp.backend.services.policy_service import PolicyService
from claims_mcp.host.agent.run_request import run_request
from claims_mcp.host.state.agent_state import AgentState
from claims_mcp.host.state.enums import RequesterType
from claims_mcp.host.state.request_decision import RequestDecision
from claims_mcp.mcp_server import server
from claims_mcp.mcp_server.server import mcp
from claims_mcp.settings import get_settings

pytestmark = pytest.mark.live

LIVE_TESTS_FOLDER = Path(__file__).parent
EXPECTED_OUTCOMES_FILE = LIVE_TESTS_FOLDER / "expected_outcomes.json"
EMPLOYEES_FILE = LIVE_TESTS_FOLDER / "data" / "employees.json"
POLICIES_FILE = LIVE_TESTS_FOLDER / "data" / "policies.json"
ESCALATION_TOOL_NAME = "flag_for_human_review"


def load_scenarios() -> list[dict[str, Any]]:
    """Read the scenarios from expected_outcomes.json, next to this file.

    Returns:
        One dict per scenario: scenario, requester_type, requester, request and expected.
    """
    expected_outcomes = json.loads(EXPECTED_OUTCOMES_FILE.read_text())
    return expected_outcomes["scenarios"]


def build_scenario_id(scenario: dict[str, Any]) -> str:
    """Return the pytest id for one scenario, e.g. "scenario-1".

    Args:
        scenario: One entry of expected_outcomes.json.

    Returns:
        "scenario-" followed by the scenario number.
    """
    return f"scenario-{scenario['scenario']}"


def install_live_services(
    patcher: pytest.MonkeyPatch, escalation_repository: JsonEscalationRepository
) -> None:
    """Point the server's four service getters at services over tests/live/data/.

    The tools call the getters through the names imported into the server module, so those
    are the names replaced (as in tests/mcp_server/).

    Args:
        patcher: Undoes every replacement when its context ends.
        escalation_repository: Where flag_for_human_review saves; the tests count its records.
    """
    employee_service = EmployeeService(JsonEmployeeRepository(EMPLOYEES_FILE))
    policy_service = PolicyService(JsonPolicyRepository(POLICIES_FILE))
    eligibility_service = EligibilityService(employee_service, policy_service)
    escalation_service = EscalationService(escalation_repository)
    patcher.setattr(server, "get_employee_service", lambda: employee_service)
    patcher.setattr(server, "get_policy_service", lambda: policy_service)
    patcher.setattr(server, "get_eligibility_service", lambda: eligibility_service)
    patcher.setattr(server, "get_escalation_service", lambda: escalation_service)


def get_called_tool_names(state: AgentState) -> list[str]:
    """Return the name of every tool call ACT made, in order.

    Args:
        state: A finished run state.

    Returns:
        Tool names; steps with an action error (no call) are left out.
    """
    called_tool_names = []
    for step in state.steps:
        if step.action is not None:
            called_tool_names.append(step.action.name)
    return called_tool_names


def get_filed_escalation_ids(state: AgentState) -> list[str]:
    """Return the escalation_id of every successful flag_for_human_review call.

    Args:
        state: A finished run state.

    Returns:
        The IDs the tool really returned, in call order.
    """
    filed_escalation_ids = []
    for step in state.steps:
        is_escalation_call = step.action is not None and step.action.name == ESCALATION_TOOL_NAME
        if is_escalation_call and step.tool_result is not None and not step.tool_result.is_error:
            escalation = json.loads(step.tool_result.content)
            filed_escalation_ids.append(escalation["escalation_id"])
    return filed_escalation_ids


def require_request_decision(state: AgentState) -> RequestDecision:
    """Return the final decision, failing the test if the run ended without one.

    Args:
        state: A finished run state.

    Returns:
        state.request_decision.
    """
    if state.request_decision is None:
        pytest.fail(f"The run ended without a decision (stop reason {state.stop_reason}).")
    return state.request_decision


@pytest.fixture(scope="module")
def anyio_backend() -> str:
    """Run on asyncio, module-scoped so the module-scoped finished_run fixture can be async."""
    return "asyncio"


@pytest.fixture(scope="module", params=load_scenarios(), ids=build_scenario_id)
async def finished_run(
    request: pytest.FixtureRequest, tmp_path_factory: pytest.TempPathFactory, anyio_backend: str
) -> dict[str, Any]:
    """Run the agent once per scenario; every test for that scenario shares the result.

    Skipped when the Foundry settings are missing, since there is no Claude to call.
    """
    settings = get_settings()
    if not settings.foundry_resource or settings.foundry_api_key is None:
        pytest.skip("Foundry settings missing: set them in .env to run the live tests.")
    scenario = request.param
    escalations_file = tmp_path_factory.mktemp("escalations") / "escalations.json"
    escalation_repository = JsonEscalationRepository(escalations_file)

    with pytest.MonkeyPatch.context() as patcher:
        install_live_services(patcher, escalation_repository)
        async with Client(mcp) as client:
            final_state = await run_request(
                client,
                RequesterType(scenario["requester_type"]),
                scenario["requester"],
                scenario["request"],
            )

    return {
        "scenario": scenario,
        "state": final_state,
        "saved_escalations": escalation_repository.list_all(),
    }


def test_run_finishes_with_a_decision(finished_run):
    """The run ends on THINK's finish (not the step limit), addressing the requester by name."""
    expected = finished_run["scenario"]["expected"]
    state = finished_run["state"]

    assert state.stop_reason == expected["stop_reason"]
    assert state.requester_name == expected["requester_name"]


def test_decision_has_expected_outcome_and_rule(finished_run):
    """The final decision has the expected outcome and deciding rule, e.g. approve under ELG-2."""
    expected = finished_run["scenario"]["expected"]

    request_decision = require_request_decision(finished_run["state"])

    assert request_decision.outcome == expected["outcome"]
    assert request_decision.rule_id == expected["rule_id"]


def test_decision_cites_expected_policy_and_date(finished_run):
    """The decision's policy_rule_id and eligible_from_date equal the expected ones, or None."""
    expected = finished_run["scenario"]["expected"]

    request_decision = require_request_decision(finished_run["state"])

    assert request_decision.policy_rule_id == expected["policy_rule_id"]
    assert request_decision.eligible_from_date == expected["eligible_from_date"]


def test_escalation_id_was_returned_by_the_tool(finished_run):
    """An escalation's ID is one flag_for_human_review returned (never invented); else None."""
    expected = finished_run["scenario"]["expected"]
    state = finished_run["state"]

    request_decision = require_request_decision(state)
    filed_escalation_ids = get_filed_escalation_ids(state)

    if expected["is_escalation_filed"]:
        assert request_decision.escalation_id in filed_escalation_ids
    else:
        assert request_decision.escalation_id is None


def test_escalation_is_saved_expected_number_of_times(finished_run):
    """flag_for_human_review is called, and an escalation saved, exactly 0 or 1 times (no dupes)."""
    expected = finished_run["scenario"]["expected"]

    called_tool_names = get_called_tool_names(finished_run["state"])
    escalation_call_count = called_tool_names.count(ESCALATION_TOOL_NAME)
    saved_escalation_count = len(finished_run["saved_escalations"])

    assert escalation_call_count == expected["escalation_call_count"]
    assert saved_escalation_count == expected["escalation_call_count"]


def test_run_calls_required_tools(finished_run):
    """Every tool the decision depends on was called, e.g. check_request_eligibility for a deny."""
    expected = finished_run["scenario"]["expected"]

    called_tool_names = get_called_tool_names(finished_run["state"])

    missing_tool_names = [
        tool_name
        for tool_name in expected["required_tool_calls"]
        if tool_name not in called_tool_names
    ]
    assert missing_tool_names == []


def test_reply_mentions_expected_facts(finished_run):
    """The reply contains each expected string, e.g. the requester's name and the rule ID."""
    expected = finished_run["scenario"]["expected"]

    request_decision = require_request_decision(finished_run["state"])

    missing_mentions = [
        mention
        for mention in expected["response_mentions"]
        if mention not in request_decision.response
    ]
    assert missing_mentions == []
