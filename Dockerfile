FROM python:3.11-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install -r requirements.txt
COPY . .
# MCP работает через стандартный ввод-вывод (stdio)
ENTRYPOINT ["python", "server.py"]