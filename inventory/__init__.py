"""Domain service layer shared by the web app, MCP and the command line.

Rules live here once; entry points (app.py, agent_api.py, manage.py) only adapt
input and output. Nothing in this package imports Flask or Werkzeug. See AGENTS.md.
"""
