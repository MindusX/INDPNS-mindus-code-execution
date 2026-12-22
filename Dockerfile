# API Gateway de Mindus Code Execution — conçue pour un Space Hugging Face « Docker » (utilisateur 1000, port 7860).
# Ce conteneur n'exécute JAMAIS de code utilisateur : il valide, authentifie, applique les quotas et délègue au runner isolé.
FROM python:3.12-slim

RUN useradd -m -u 1000 user
ENV HOME=/home/user PATH=/home/user/.local/bin:$PATH PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 \
    PORT=7860 APP_ENV=production
WORKDIR $HOME/app

COPY --chown=user requirements.txt .
USER user
RUN pip install --no-cache-dir --upgrade pip && pip install --no-cache-dir -r requirements.txt

COPY --chown=user mindus_code_execution ./mindus_code_execution
COPY --chown=user app.py wsgi.py ./

EXPOSE 7860
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD python -c "import urllib.request,os;urllib.request.urlopen('http://127.0.0.1:'+os.environ.get('PORT','7860')+'/health',timeout=4)"

# UN seul worker : les sessions sont en mémoire. La concurrence passe par les threads.
CMD ["sh", "-c", "exec gunicorn app:app --bind 0.0.0.0:${PORT:-7860} --workers 1 --threads 8 --timeout 180 --graceful-timeout 20 --access-logfile - --log-level warning"]
