FROM python:3.12-slim
WORKDIR /app
ENV PIP_DEFAULT_TIMEOUT=120 PIP_RETRIES=10
# Dependencies first, in their own layer: a code change doesn't reinstall them.
COPY pyproject.toml ./
RUN mkdir -p src/gen2_ifarm && touch src/gen2_ifarm/__init__.py && pip install --no-cache-dir . && pip uninstall -y gen2-ifarm
COPY src ./src
RUN pip install --no-cache-dir --no-deps .
EXPOSE 8000
CMD ["python", "-m", "gen2_ifarm"]
