"""Yard Trade services - the physical market-yard lifecycle (gate -> lot -> auction -> weighment -> dispatch -> money).

Conventions (same as the rest of the app): services never commit - the blueprint's `run()` / `json_run()` owns the
transaction; failures raise `ServiceError` subclasses; every critical action writes an audit row.
"""
