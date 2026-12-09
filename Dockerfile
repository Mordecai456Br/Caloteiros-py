# Imagem base oficial do Python, versão "slim" (menor)
FROM python:3.12-slim

# Evita arquivos .pyc e garante logs sem buffer
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

# Copiamos primeiro só o requirements.txt para aproveitar o cache de camadas:
# se o código mudar mas as dependências não, esta etapa não é refeita.
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Agora copiamos o restante do código
COPY . .

# Porta padrão utilizada pela API FastAPI
EXPOSE 8000

# Uvicorn é o servidor ASGI utilizado pelo FastAPI em produção
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "2"]
