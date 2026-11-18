"""Example agents, cases and configurations for agenttrace-runner.

Registries (pass one to ``python -m agenttrace_runner run --registry ...``):

* ``runner_examples.react_entrypoint:ENTRYPOINTS``     the real, unmodified external ReAct agent (needs LangChain
  and local Ollama);
* ``runner_examples.sample_ticket_agent:ENTRYPOINTS``  the deterministic sample agent (write/irreversible tools).

Registries are separate modules so the sample suite does not import LangChain.
"""
