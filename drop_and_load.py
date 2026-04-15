from sqlalchemy import create_engine, text
import os
from dotenv import load_dotenv

load_dotenv()
url = os.getenv('TEST_PG_URL', '').replace('psycopg2', 'psycopg')
engine = create_engine(url)

try:
    with engine.connect().execution_options(isolation_level='AUTOCOMMIT') as conn:
        conn.execute(text('DROP SCHEMA public CASCADE; CREATE SCHEMA public; GRANT ALL ON SCHEMA public TO postgres; GRANT ALL ON SCHEMA public TO public;'))
    print('Schema dropped and recreated successfully.')
except Exception as e:
    print('Error:', e)
