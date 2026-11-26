# E6: base image for agent code run by `agenttrace_runner --isolation container`.
#
# It contains only Python and the case worker's dependencies. The runner and SDK are NOT baked in: the runner mounts
# its own trusted copy read-only at run time, together with the agent's code. Agents with more dependencies build
# FROM this image (in a trusted, reviewed Dockerfile), never from the pull request under test.
#
#   docker build -t agenttrace-agent:local runner/container
FROM python:3.12-slim@sha256:191083cdf6c7bda8c76158983163ead5d5cf7b77cf3033e805bb0f5296f51b4b
COPY requirements.txt /tmp/requirements.txt
RUN python -m pip install --no-cache-dir --no-deps --disable-pip-version-check -r /tmp/requirements.txt \
    && rm /tmp/requirements.txt \
    && python -c "import pydantic, httpx"
USER 65534:65534
