"""The demo distributed application the chaos platform runs experiments against.

Four services — gateway, orders, inventory and payments — over a demo-app
Postgres and Redis, each instrumented with the OpenTelemetry SDK. The
resilience behaviour of every hop is fixed in :mod:`demo_app.policies`.
"""

__version__ = "0.1.0"
