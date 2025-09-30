import json
import os
import boto3
import psycopg2
import logging

# Configuração do logger
logger = logging.getLogger()
logger.setLevel(logging.INFO)

# Variáveis globais para reutilizar a conexão
db_connection = None
db_credentials = None

def get_db_credentials():
    """Busca as credenciais do banco de dados no AWS Secrets Manager."""
    global db_credentials
    if db_credentials:
        return db_credentials

    secret_arn = os.environ.get('SECRET_ARN')
    if not secret_arn:
        raise Exception("Variável de ambiente SECRET_ARN não configurada.")

    client = boto3.client('secretsmanager')
    try:
        logger.info("Buscando segredo do Secrets Manager.")
        get_secret_value_response = client.get_secret_value(SecretId=secret_arn)
        secret = get_secret_value_response['SecretString']
        db_credentials = json.loads(secret)
        logger.info("Segredo obtido com sucesso.")
        return db_credentials
    except Exception as e:
        logger.error(f"Erro ao buscar segredo: {e}")
        raise e

def get_db_connection():
    """Cria e retorna uma conexão com o banco de dados PostgreSQL."""
    global db_connection
    if db_connection:
        # Verifica se a conexão ainda está ativa
        try:
            db_connection.cursor().execute("SELECT 1")
            return db_connection
        except psycopg2.OperationalError:
            db_connection = None # Conexão perdida, recriar

    try:
        creds = get_db_credentials()
        logger.info(f"Conectando ao banco de dados no host {creds['host']}.")
        db_connection = psycopg2.connect(
            host=creds['host'],
            user=creds['username'],
            password=creds['password'],
            dbname=creds['dbname'],
            port=5432
        )
        logger.info("Conexão com o banco de dados estabelecida com sucesso.")
        return db_connection
    except Exception as e:
        logger.error(f"Erro ao conectar ao banco de dados: {e}")
        raise e

def format_response(status_code, body):
    """Formata a resposta da API."""
    return {
        "statusCode": status_code,
        "headers": {
            "Content-Type": "application/json",
            "Access-Control-Allow-Origin": "*", # Permite CORS de qualquer origem
            "Access-Control-Allow-Methods": "GET, POST, PUT, DELETE, OPTIONS",
            "Access-Control-Allow-Headers": "Content-Type,X-Amz-Date,Authorization,X-Api-Key,X-Amz-Security-Token"
        },
        "body": json.dumps(body, default=str) # Usa default=str para lidar com tipos como datetime
    }

def map_row_to_json(row, cursor):
    """Mapeia uma linha do banco para o formato JSON esperado."""
    desc = cursor.description
    ad_dict = {desc[i][0]: value for i, value in enumerate(row)}
    
    return {
        "id": ad_dict.get("id"),
        "active": ad_dict.get("active"),
        "title": ad_dict.get("title"),
        "bodyText": ad_dict.get("body_text"),
        "mediaType": ad_dict.get("media_type"),
        "mediaUrl": ad_dict.get("media_url"),
        "audioUrl": ad_dict.get("audio_url"),
        "durationSeconds": ad_dict.get("duration_seconds"),
        "ctaButton": {
            "text": ad_dict.get("cta_button_text"),
            "link": ad_dict.get("cta_button_link")
        },
        "createdAt": ad_dict.get("created_at")
    }

def handler(event, context):
    """Função principal que processa as requisições da API."""
    try:
        conn = get_db_connection()
        cursor = conn.cursor()

        http_method = event.get('httpMethod')
        path = event.get('path')
        
        logger.info(f"Recebida requisição: {http_method} {path}")

        # Rota pública para o app
        if http_method == 'GET' and path == '/advertisement/current':
            sql = """
                SELECT id, active, title, body_text, media_type, media_url, audio_url, duration_seconds, cta_button_text, cta_button_link, created_at
                FROM advertisements
                WHERE active = true
                ORDER BY created_at DESC
                LIMIT 1;
            """
            cursor.execute(sql)
            result = cursor.fetchone()
            if result:
                ad = map_row_to_json(result, cursor)
                return format_response(200, ad)
            return format_response(404, {"message": "No active advertisement found."})

        # Rotas de Admin
        elif path.startswith('/admin/advertisements'):
            # Listar todos
            if http_method == 'GET':
                cursor.execute("SELECT * FROM advertisements ORDER BY created_at DESC;")
                ads = [map_row_to_json(row, cursor) for row in cursor.fetchall()]
                return format_response(200, ads)

            # Criar novo
            elif http_method == 'POST':
                body = json.loads(event['body'])
                sql = """
                    INSERT INTO advertisements (title, body_text, media_type, media_url, audio_url, duration_seconds, cta_button_text, cta_button_link, active)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id;
                """
                cursor.execute(sql, (
                    body.get('title'), body.get('bodyText'), body.get('mediaType'), body.get('mediaUrl'),
                    body.get('audioUrl'), body.get('durationSeconds'), body.get('ctaButton', {}).get('text'),
                    body.get('ctaButton', {}).get('link'), body.get('active', False)
                ))
                new_id = cursor.fetchone()[0]
                conn.commit()
                return format_response(201, {"message": "Advertisement created successfully.", "id": new_id})

            # Atualizar ou Deletar por ID
            elif event.get("pathParameters") and "id" in event.get("pathParameters"):
                try:
                    ad_id = int(event['pathParameters']['id'])
                except (KeyError, ValueError):
                    return format_response(400, {"message": "Invalid or missing advertisement ID."})

                # Atualizar
                if http_method == 'PUT':
                    body = json.loads(event['body'])
                    # Constrói a query de update dinamicamente para não sobrescrever campos não passados
                    fields_to_update = []
                    params = []
                    
                    # Mapeia os campos do JSON para as colunas do banco
                    field_map = {
                        'title': 'title', 'bodyText': 'body_text', 'mediaType': 'media_type',
                        'mediaUrl': 'media_url', 'audioUrl': 'audio_url', 'durationSeconds': 'duration_seconds',
                        'active': 'active'
                    }
                    
                    for key, col in field_map.items():
                        if key in body:
                            fields_to_update.append(f"{col} = %s")
                            params.append(body[key])
                    
                    if 'ctaButton' in body:
                        if 'text' in body['ctaButton']:
                            fields_to_update.append("cta_button_text = %s")
                            params.append(body['ctaButton']['text'])
                        if 'link' in body['ctaButton']:
                            fields_to_update.append("cta_button_link = %s")
                            params.append(body['ctaButton']['link'])

                    if not fields_to_update:
                        return format_response(400, {"message": "No fields to update."})

                    sql = f"UPDATE advertisements SET { ', '.join(fields_to_update)} WHERE id = %s;"
                    params.append(ad_id)
                    
                    cursor.execute(sql, tuple(params))
                    conn.commit()
                    
                    if cursor.rowcount == 0:
                        return format_response(404, {"message": "Advertisement not found."})
                    return format_response(200, {"message": f"Advertisement {ad_id} updated successfully."})

                # Deletar
                elif http_method == 'DELETE':
                    cursor.execute("DELETE FROM advertisements WHERE id = %s;", (ad_id,))
                    conn.commit()
                    if cursor.rowcount == 0:
                        return format_response(404, {"message": "Advertisement not found."})
                    return format_response(200, {"message": f"Advertisement {ad_id} deleted successfully."})

        # Resposta para rotas não encontradas
        return format_response(404, {"message": "Not Found"})

    except Exception as e:
        logger.error(f"Handler error: {e}")
        # Tenta reverter transações em caso de erro
        if db_connection:
            try:
                db_connection.rollback()
            except Exception as rollback_e:
                logger.error(f"Rollback error: {rollback_e}")
        return format_response(500, {"error": "Internal Server Error", "details": str(e)})
    finally:
        # Fecha o cursor para liberar recursos
        if 'cursor' in locals() and cursor:
            cursor.close()