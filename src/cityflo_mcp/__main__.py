"""Run the Cityflo MCP server over stdio."""

from cityflo_mcp.server import mcp

if __name__ == "__main__":
    mcp.run()
