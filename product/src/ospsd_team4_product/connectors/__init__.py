"""The real provider connectors (#112 Trello, #113 Google Calendar, #114
Dropbox).

This is the only package that imports a provider's SDK or implementation, or
`httpx` for a provider's OAuth endpoints. Nothing else imports it: each
connector is reached through its `*_CONNECTOR` import path
(connections/connector.py `load_connectors`), so importing the app loads no
provider SDK (tests/test_import_boundary.py).
"""
