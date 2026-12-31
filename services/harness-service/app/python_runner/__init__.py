"""The Python tool runner: a separate deployment, started with
``python runner_main.py`` from this image, that runs custom Python tools in
Monty (sandbox.py) for harness (app/gateway/services/python_tools/client.py).

It holds none of harness's secrets (no database, Redis, internal-service
token or credential encryption key) and is reached only by harness. Nothing in
harness's own process imports this package."""
