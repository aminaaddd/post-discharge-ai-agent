"""
mcp_datagouv.py : our app talks to the OFFICIAL MCP server of data.gouv.fr.

data.gouv.fr (the French open data platform) has its own MCP server since February 2026:
    https://mcp.data.gouv.fr/mcp        (official, read only, no key)
It gives "tools" to read the public datasets. We use 2 of them:
    search_datasets         -> find the FINESS dataset (all the health places of France)
    list_dataset_resources  -> its files: we take the newest one WITH GPS positions

finess.py then downloads this public file once, and makes data/places.json for the map.
So the map always uses the newest official file, found by the MCP server, and NOTHING
about the patient is ever sent (his position stays in his browser and in our app).

The MCP server answers with TEXT (made for chatbots). We read this text with simple rules.
If the MCP server does not answer, finess.py asks the normal data.gouv.fr API instead.

Needs: pip install mcp
"""

import asyncio
import os
import re

import official_sources as official

MCP_URL = os.environ.get("DATAGOUV_MCP_URL", "https://mcp.data.gouv.fr/mcp")
TIMEOUT = 20                    # seconds


# =====================================================================
# 1. Call one tool of the MCP server
# =====================================================================
async def _call(tool, arguments):
    from mcp import ClientSession
    try:
        from mcp.client.streamable_http import streamable_http_client as http_client     # mcp version 2
    except ImportError:
        from mcp.client.streamable_http import streamablehttp_client as http_client      # mcp version 1
    async with http_client(MCP_URL) as streams:
        read, write = streams[0], streams[1]
        async with ClientSession(read, write) as session:
            await session.initialize()
            result = await session.call_tool(tool, arguments)
            return "".join(getattr(part, "text", "") for part in getattr(result, "content", []) or [])


def call_tool(tool, arguments):
    """Call a tool of the data.gouv.fr MCP server and return its text answer (or raise SourceError)."""
    try:
        return asyncio.run(asyncio.wait_for(_call(tool, arguments), TIMEOUT))
    except ImportError as error:
        raise official.SourceError("pip install mcp") from error
    except Exception as error:                       # no internet, server down, timeout...
        raise official.SourceError(f"data.gouv.fr MCP: {type(error).__name__}") from error


# =====================================================================
# 2. Read the text answers
# =====================================================================
def read_ids(text, label):
    """All the values after "ID:" or "Resource ID:" in the answer."""
    return re.findall(rf"^\s*{label}:\s*(\S+)", text, re.M)


def read_resources(text):
    """[{"id", "format", "size_mb"}] from the answer of list_dataset_resources."""
    resources = []
    for block in re.split(r"\n\s*\n", text):
        rid = re.search(r"Resource ID:\s*(\S+)", block)
        if not rid:
            continue
        fmt = re.search(r"Format:\s*(\S+)", block)
        size = re.search(r"Size:\s*([\d.]+)\s*(B|KB|MB|GB)", block)
        mb = None
        if size:
            mb = float(size.group(1)) * {"B": 1e-6, "KB": 1e-3, "MB": 1, "GB": 1000}[size.group(2)]
        resources.append({"id": rid.group(1), "format": (fmt.group(1).lower() if fmt else ""), "size_mb": mb})
    return resources


def read_rows(text):
    """The rows of query_resource_data: "  Row 1:" then "    column: value" lines."""
    rows, row = [], None
    for line in text.splitlines():
        if re.match(r"^\s*Row \d+:\s*$", line):
            row = {}
            rows.append(row)
        elif row is not None:
            match = re.match(r"^\s{4,}([^:]+):\s?(.*)$", line)
            if match:
                row[match.group(1).strip()] = match.group(2).strip()
            elif line.strip() and not line.startswith(" "):
                row = None                             # the end of the rows
    return rows


def read_columns(text):
    match = re.search(r"^Columns:\s*(.+)$", text, re.M)
    return [c.strip() for c in match.group(1).split(",")] if match else []


# =====================================================================
# 3. The newest FINESS file with positions (used by finess.py to download it once)
# =====================================================================
def find_finess_geo_url(known_dataset_id):
    """Ask the MCP server: which dataset is FINESS, and which file has the positions ("géolocalisés")?
    Return the download address of this file, or None."""
    found = call_tool("search_datasets", {"query": "FINESS établissements", "page_size": 5})
    ids = read_ids(found, "ID")
    if known_dataset_id in ids:                       # the official dataset of the Ministry first
        ids.remove(known_dataset_id)
        ids.insert(0, known_dataset_id)
    for dataset_id in ids[:3]:
        text = call_tool("list_dataset_resources", {"dataset_id": dataset_id})
        for block in re.split(r"\n\s*\n", text):
            if "olocalis" not in block.lower() or not re.search(r"Format:\s*csv", block, re.I):
                continue
            url = re.search(r"URL:\s*(https://\S+)", block)
            if url:
                return url.group(1)
            rid = re.search(r"Resource ID:\s*(\S+)", block)
            if rid:                                    # the stable data.gouv.fr address of a resource
                return "https://www.data.gouv.fr/fr/datasets/r/" + rid.group(1)
    return None


# Quick test (needs internet):  python mcp_datagouv.py
if __name__ == "__main__":
    print(find_finess_geo_url("53699569a3a729239d2046eb"))
