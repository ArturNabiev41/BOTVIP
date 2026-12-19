FROM python:3.11-slim
WORKDIR /app
RUN pip install --no-cache-dir requests
COPY subbot.py .
ENV PORT=7860
CMD ["python", "-u", "subbot.py"]
