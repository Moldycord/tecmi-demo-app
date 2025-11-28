import os
import io
import logging
import pandas as pd
from flask import Flask, render_template, request, redirect, url_for
from sqlalchemy import create_engine, text
from dotenv import load_dotenv
import boto3
import plotly.express as px

# Configuración inicial y carga de variables de entorno
load_dotenv()
logging.basicConfig(level=logging.INFO)

# --- Configuración de la Aplicación ---
app = Flask(__name__)

# Configuración de AWS y RDS desde variables de entorno
S3_BUCKET_NAME = os.getenv("S3_BUCKET_NAME")
S3_KEY = os.getenv("S3_KEY")
AWS_REGION = os.getenv("AWS_REGION")

# Cadena de conexión a RDS
DATABASE_URL = os.getenv("DATABASE_URL")
DB_TABLE_NAME = "salarios_data"

# Inicializar S3 client (Fallback)
s3_client = None
try:
    s3_client = boto3.client('s3', region_name=AWS_REGION)
except Exception as e:
    logging.warning(f"No se pudo inicializar cliente S3 (No crítico si los datos son públicos): {e}")

# Inicializar Engine de Base de Datos
db_engine = None
if DATABASE_URL:
    try:
        db_engine = create_engine(DATABASE_URL)
        logging.info("Motor de Base de Datos inicializado correctamente.")
    except Exception as e:
        logging.error(f"Error al inicializar el motor de DB: {e}")

# --- Funciones de Lógica ---

def download_and_process_csv(bucket: str, key: str) -> pd.DataFrame or None:
    """
    Descarga el CSV, limpia los datos y fuerza tipos numéricos para evitar errores en gráficos.
    """
    try:
        # Construir la URL pública estándar de S3
        s3_url = f"https://{bucket}.s3.{AWS_REGION}.amazonaws.com/{key}"
        logging.info(f"Intentando leer archivo público desde: {s3_url}")
        
        # Leer CSV
        df = pd.read_csv(s3_url)
        
        # 1. Normalizar nombres de columnas
        df.columns = df.columns.str.lower().str.replace(' ', '_').str.replace("'", "")
        
        # 2. LIMPIEZA DE DATOS CRÍTICA
        # Convertir a numérico, convirtiendo errores (texto en campos numéricos) en NaN
        if 'salary' in df.columns:
            df['salary'] = pd.to_numeric(df['salary'], errors='coerce')
            
        if 'years_of_experience' in df.columns:
            df['years_of_experience'] = pd.to_numeric(df['years_of_experience'], errors='coerce')
            
        if 'age' in df.columns:
             df['age'] = pd.to_numeric(df['age'], errors='coerce')

        # Eliminar filas que tengan valores nulos (NaN) en las columnas clave
        rows_before = len(df)
        df = df.dropna(subset=['salary', 'years_of_experience', 'job_title'])
        rows_after = len(df)
        
        logging.info(f"Limpieza completada: Se eliminaron {rows_before - rows_after} filas inválidas.")

        return df

    except Exception as e:
        logging.error(f"Fallo al leer o limpiar CSV: {e}")
        # Fallback para intentar con boto3 si la URL falla
        if s3_client:
            try:
                logging.info("Intentando fallback con boto3...")
                obj = s3_client.get_object(Bucket=bucket, Key=key)
                df = pd.read_csv(obj['Body'])
                # Repetir limpieza básica
                df.columns = df.columns.str.lower().str.replace(' ', '_').str.replace("'", "")
                df['salary'] = pd.to_numeric(df['salary'], errors='coerce')
                df['years_of_experience'] = pd.to_numeric(df['years_of_experience'], errors='coerce')
                df = df.dropna(subset=['salary', 'years_of_experience'])
                return df
            except Exception as boto_error:
                logging.error(f"También falló boto3: {boto_error}")
        return None

def write_data_to_rds(df: pd.DataFrame, table_name: str) -> int:
    """Inserta los datos del DataFrame en la tabla de RDS."""
    if not db_engine:
        logging.error("Motor de Base de Datos no disponible.")
        return 0

    try:
        logging.info(f"Escribiendo {len(df)} filas limpias en {table_name}...")
        df.to_sql(table_name, db_engine, if_exists='replace', index=False)
        return len(df)
    except Exception as e:
        logging.error(f"Fallo al escribir datos en RDS: {e}")
        return 0

def fetch_data_from_rds(table_name: str) -> pd.DataFrame or None:
    """Recupera datos de RDS."""
    if not db_engine:
        logging.error("Motor no disponible.")
        return None
    try:
        query = f"SELECT * FROM {table_name}"
        df = pd.read_sql(query, db_engine)
        return df
    except Exception as e:
        logging.error(f"Fallo al leer datos: {e}")
        return None

def generate_graphs(df: pd.DataFrame) -> dict:
    """Genera gráficos de Plotly."""
    if df.empty:
        return {"error": "No hay datos para generar gráficos."}

    # Asegurarnos de que los tipos son correctos antes de graficar (doble chequeo)
    df['salary'] = pd.to_numeric(df['salary'], errors='coerce')
    df['years_of_experience'] = pd.to_numeric(df['years_of_experience'], errors='coerce')
    df = df.dropna(subset=['salary', 'years_of_experience'])
    
    # --- LOGGING PARA DEPURACIÓN EN CONSOLA ---
    logging.info("--- INSPECCIÓN DE DATOS PARA GRÁFICOS ---")
    logging.info(f"Filas totales disponibles: {len(df)}")
    logging.info(f"Muestra de datos (Head):\n{df[['job_title', 'salary', 'years_of_experience']].head()}")
    # ------------------------------------------

    if df.empty:
        return {"error": "Los datos no contienen valores numéricos válidos para graficar."}

    # Gráfico 1: Scatter Plot
    # Usamos template='plotly_white' para asegurar fondo limpio
    fig1 = px.scatter(
        df, 
        x='years_of_experience', 
        y='salary', 
        color='education_level',
        title='Salario vs. Experiencia',
        hover_data=['job_title'],
        template='plotly_white'
    )
    # Forzamos layout responsivo en el JSON
    fig1.update_layout(autosize=True) 

    # Gráfico 2: Bar Chart
    avg_salary_by_job = df.groupby('job_title')['salary'].mean().sort_values(ascending=False).head(10).reset_index()
    fig2 = px.bar(
        avg_salary_by_job, 
        x='job_title', 
        y='salary', 
        title='Top 10 Títulos por Salario',
        color='salary',
        color_continuous_scale=px.colors.sequential.Viridis,
        template='plotly_white'
    )
    fig2.update_layout(xaxis={'categoryorder':'total descending'}, autosize=True)

    json_scatter = fig1.to_json()
    json_bar = fig2.to_json()
    
    logging.info(f"Gráficos generados. Tamaño JSON Scatter: {len(json_scatter)} bytes.")

    return {
        "scatter_plot": json_scatter,
        "bar_chart": json_bar
    }


# --- Rutas ---
@app.route('/', methods=['GET', 'POST'])
def index():
    message = None
    data_count = 0
    graphs = None

    if request.method == 'POST':
        try:
            df = download_and_process_csv(S3_BUCKET_NAME, S3_KEY)
            if df is None:
                message = "Error: Fallo al descargar CSV."
            else:
                data_count = write_data_to_rds(df, DB_TABLE_NAME)
                if data_count > 0:
                    message = f"Éxito: {data_count} registros válidos insertados en RDS."
                    df_rds = fetch_data_from_rds(DB_TABLE_NAME)
                    if df_rds is not None: graphs = generate_graphs(df_rds)
                else:
                    message = "Error al insertar en RDS."
        except Exception as e:
            message = f"Error: {e}"
            logging.error(e)
            
        if graphs is None and data_count > 0:
             df_rds = fetch_data_from_rds(DB_TABLE_NAME)
             if df_rds is not None: graphs = generate_graphs(df_rds)

    elif request.method == 'GET':
        df_rds = fetch_data_from_rds(DB_TABLE_NAME)
        if df_rds is not None and not df_rds.empty:
            graphs = generate_graphs(df_rds)
            data_count = len(df_rds)
            message = f"Mostrando datos de RDS ({data_count} registros)."
        else:
            message = "Sin datos. Presione Iniciar."

    return render_template('index.html', message=message, s3_bucket=S3_BUCKET_NAME, s3_key=S3_KEY, data_count=data_count, graphs=graphs)


if __name__ == '__main__':
    app.run(host='0.0.0.0', port=8080, debug=True)