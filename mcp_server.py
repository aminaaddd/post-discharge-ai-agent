"""
mcp_server.py : the OFFICIAL SOURCES of the project, given to an AI assistant with MCP.

What is MCP? (Model Context Protocol)
  A standard way to give "tools" to an AI assistant (Claude Desktop, VS Code, other MCP clients).
  The AI can then ASK these tools for real information, instead of inventing it.
  Here, each tool reads an OFFICIAL French source (see official_sources.py) and its answer always
  says the source and the date. The tools only READ: they change nothing.

The tools:
  - national_health_numbers : 15, 112, 114, 116 117, 3237 (service-public.gouv.fr)
  - geocode_address         : a postal code / city -> a position (API Adresse, IGN)
  - places_near             : labs, imaging centers, hospitals, pharmacies near a position (FINESS)
  - find_health_professional: a doctor in the official directory (Annuaire Santé, ANS) - needs ESANTE_API_KEY
  - find_health_structures  : hospitals, labs... of a city in the official directory (Annuaire Santé)
  - medicine_official_page  : the official page of a medicine (BDPM)

How to run it:
  pip install mcp
  python mcp_server.py                 (the AI client starts it: it talks through stdin/stdout)

To use it in Claude Desktop, add this to its config file (claude_desktop_config.json):
  "mcpServers": { "suivi-sources-officielles": {
      "command": "python", "args": ["C:/Users/.../MLB/mcp_server.py"],
      "env": { "ESANTE_API_KEY": "your-key" } } }

Safety: no patient data goes to these tools (only a postal code, a city or a doctor's name).
"""

try:
    from mcp.server.mcpserver import MCPServer          # mcp version 2
except ImportError:                                     # mcp version 1 (older name)
    from mcp.server.fastmcp import FastMCP as MCPServer

import official_sources as official

server = MCPServer(
    "suivi-sources-officielles",
    instructions=("Official French health sources for a post-hospital follow-up app. "
                  "Every answer has 'source', 'url' and 'retrieved_on': always tell them to the user. "
                  "Never invent a phone number or an address. Never give medical advice. "
                  "In a life-threatening emergency, the number is 15 (SAMU) or 112."),
)


def safe(call, *args, **kwargs):
    """Run an official source. If it can't answer, say it clearly (no invented answer)."""
    try:
        return call(*args, **kwargs)
    except official.SourceError as error:
        return {"data": None, "error": str(error), "source": "", "url": ""}


@server.tool()
def national_health_numbers(lang: str = "fr") -> dict:
    """French national health and emergency numbers (15, 112, 114, 116 117, 3237), checked on official sites."""
    return official.national_numbers("en" if lang == "en" else "fr")


@server.tool()
def geocode_address(address: str) -> dict:
    """Turn a French postal code, city or address into latitude/longitude (API Adresse, IGN)."""
    return safe(official.geocode, address)


@server.tool()
def places_near(latitude: float, longitude: float, kind: str, limit: int = 8) -> dict:
    """Closest places of a kind: "lab" (blood tests), "imaging" (X-ray, scan, MRI, ultrasound),
    "pharmacy" or "hospital", sorted by distance. Data: FINESS (ANS). Never ranked by quality."""
    return official.places_near(latitude, longitude, kind, limit=max(1, min(limit, 20)))


@server.tool()
def find_health_professional(family_name: str, given_name: str = "") -> dict:
    """Find a health professional in the official Annuaire Santé (RPPS): name, RPPS number,
    secure health e-mail (MSSanté) and workplace phones when they are public."""
    return safe(official.find_professional, family_name, given_name or None)


@server.tool()
def find_health_structures(postal_code: str = "", city: str = "", name: str = "") -> dict:
    """Hospitals, clinics, labs... of the official Annuaire Santé, by postal code, city or name."""
    return safe(official.find_organizations, postal_code or None, city or None, name or None)


@server.tool()
def medicine_official_page(medicine_name: str) -> dict:
    """Link to the official page of a medicine in the French public medicines database (BDPM).
    Gives links only, never advice."""
    return official.medicine_page(medicine_name)


if __name__ == "__main__":
    server.run()          # stdio: the AI client starts this program and talks to it
