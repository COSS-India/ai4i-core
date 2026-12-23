"""Custom Python tools (source_type ``custom_python``): a script whose
``class Tools`` methods are tools, as in Open WebUI. parser.py reads their
definitions from the AST; client.py sends their calls to the Python tool
runner (app/python_runner/), which runs them in the Monty sandbox."""
