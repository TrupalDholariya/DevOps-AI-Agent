FROM python:3.10-slim
WORKDIR /srv
COPY requirements.lock .
RUN pip install --no-cache-dir -r requirements.lock
ENV PYTHONDONTWRITEBYTECODE=1
COPY alembic.ini .
COPY migrations migrations
COPY agent agent
COPY tests tests
COPY scripts/evaluate_diagnosis.py scripts/
COPY scripts/evaluate_suite.py scripts/
COPY scripts/review_demo.py scripts/
COPY integration_tests integration_tests
COPY monitoring/tests/fixtures monitoring/tests/fixtures
COPY monitoring/prometheus/alerts.yml monitoring/prometheus/alerts.yml
USER 10001
CMD ["python","-m","uvicorn","agent.main:app","--host","0.0.0.0","--no-access-log"]
