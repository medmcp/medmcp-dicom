"""MCP server entrypoint for medmcp-dicom."""

from importlib.resources import files as _pkg_files

from mcp.server.fastmcp import FastMCP

from medmcp_dicom import __version__
from medmcp_dicom.effects import tool_effect
from medmcp_dicom.tools.analyze import convert_to_nifti
from medmcp_dicom.tools.bids import build_bids_dataset
from medmcp_dicom.tools.classify_series import classify_series
from medmcp_dicom.tools.convert import convert_dcm_to_nifti
from medmcp_dicom.tools.explore_bids import explore_bids
from medmcp_dicom.tools.explore_dicom import explore_dicom
from medmcp_dicom.tools.inspect_nifti import inspect_nifti

mcp = FastMCP("medmcp-dicom")

# Report this stack's own version in the MCP handshake (serverInfo.version). FastMCP
# takes no version argument and otherwise reports the mcp library's version.
mcp._mcp_server.version = __version__  # pyright: ignore[reportPrivateUsage]

mcp.add_tool(explore_dicom, **tool_effect("read_only"))
# Writes its per-series table to <root_dir>/.medmcp/classify_series.csv; reads the DICOM.
mcp.add_tool(classify_series, **tool_effect("writes_new"))
mcp.add_tool(explore_bids, **tool_effect("read_only"))
mcp.add_tool(convert_dcm_to_nifti, **tool_effect("writes_new"))
mcp.add_tool(build_bids_dataset, **tool_effect("destructive"))
mcp.add_tool(inspect_nifti, **tool_effect("read_only"))
mcp.add_tool(convert_to_nifti, **tool_effect("writes_new"))


def server_config() -> dict[str, object]:
    """Return MCP server metadata for autodiscovery by the local agent."""
    return {
        "name": "medmcp-dicom",
        "command": "medmcp-dicom",
        "tool_timeout_sec": 1800.0,
        "skills_path": str(_pkg_files("medmcp_dicom") / "skills"),
    }


def main() -> None:
    """Launch the MCP server over stdio (JSON-RPC)."""
    mcp.run(transport="stdio")
