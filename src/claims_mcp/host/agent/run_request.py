"""run_request: handle one request end to end over an open MCP connection.

The one place that wires the agent together (model adapter, tool and template gateways, state),
shared by the CLI, run_demo and the live tests.
"""

from mcp import Client

from claims_mcp.host.agent.build_state import build_state
from claims_mcp.host.agent.run_agent import run_agent
from claims_mcp.host.gateways.templates.mcp_template_gateway import McpTemplateGateway
from claims_mcp.host.gateways.tools.mcp_tool_gateway import McpToolGateway
from claims_mcp.host.llm.adapter_provider import create_chat_model_adapter
from claims_mcp.host.state.agent_state import AgentState
from claims_mcp.host.state.enums import RequesterType
from claims_mcp.settings import get_settings


async def run_request(
    client: Client, requester_type: RequesterType, requester: str, request: str
) -> AgentState:
    """Run the agent (plan, ReAct loop, reflection) on one request and return the finished state.

    Args:
        client: An open MCP client, to the running server or to an in-process one.
        requester_type: Employee or contractor.
        requester: An employee's ID, or a contractor's full name.
        request: The request in the requester's own words.

    Returns:
        The finished AgentState: plan, steps, stop_reason and, on a finish, the final decision.
    """
    settings = get_settings()
    adapter = create_chat_model_adapter()
    tool_gateway = McpToolGateway(client)
    template_gateway = McpTemplateGateway(client)
    tool_specs = await tool_gateway.list_tool_specs()
    state = build_state(requester_type, requester, request, tool_specs, settings)
    return await run_agent(state, adapter, tool_gateway, template_gateway)
