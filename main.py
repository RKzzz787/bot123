import os
import random
import sqlite3
import logging
import base64
import time
from datetime import datetime, timezone

import discord
from discord import app_commands
from discord.ext import commands, tasks
import aiohttp
from dotenv import load_dotenv
load_dotenv()
# ---------- CONFIG ------------
TOKEN = os.getenv("DISCORD_TOKEN")
STABILITY_API_KEY = os.getenv("STABILITY_API_KEY")  # Para generación de imágenes
GROQ_API_KEY = os.getenv("GROQ_API_KEY")      # Para chat avanzado

# Configuración de logging
logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')
logger = logging.getLogger('discord_bot')

# Base de datos
DB_PATH = os.path.join(os.getcwd(), "bot_data.db")  # Ruta absoluta para evitar errores

# ------------------------------

intents = discord.Intents.default()
intents.message_content = True
intents.messages = True
bot = commands.Bot(command_prefix="!", intents=intents)
tree = bot.tree

# ------------------ BASE DE DATOS -------------------
def init_db():
    conn = None
    try:
        conn = sqlite3.connect(DB_PATH)
        cur = conn.cursor()
        
        # Tabla para configuración de canales
        cur.execute("""
        CREATE TABLE IF NOT EXISTS revive_channels (
            guild_id INTEGER,
            channel_id INTEGER,
            enabled INTEGER DEFAULT 1,
            min_sec INTEGER DEFAULT 60,
            max_sec INTEGER DEFAULT 120,
            random_time INTEGER DEFAULT 0,
            PRIMARY KEY (guild_id, channel_id)
        )""")
        
        # Tabla para mensajes de revive
        cur.execute("""
        CREATE TABLE IF NOT EXISTS revive_messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            guild_id INTEGER,
            channel_id INTEGER,
            message TEXT,
            role_id INTEGER
        )""")
        
        conn.commit()
        logger.info("Base de datos inicializada correctamente")
    except Exception as e:
        logger.error(f"Error al inicializar DB: {str(e)}")
    finally:
        if conn:
            conn.close()

# ----------------- GENERACIÓN DE IMÁGENES -----------------
async def generate_image(prompt: str) -> str:
    """Genera imágenes usando Stability AI"""
    if not STABILITY_API_KEY:
        return "Error: Configura STABILITY_API_KEY en tus variables de entorno"
    
    url = "https://api.stability.ai/v1/generation/stable-diffusion-xl-1024-v1-0/text-to-image"
    headers = {
        "Authorization": f"Bearer {STABILITY_API_KEY}",
        "Content-Type": "application/json"
    }
    payload = {
        "text_prompts": [{"text": prompt, "weight": 1}],
        "cfg_scale": 7,
        "height": 1024,
        "width": 1024,
        "samples": 1,
        "steps": 30
    }
    
    try:
        async with aiohttp.ClientSession() as session:
            async with session.post(url, headers=headers, json=payload) as resp:
                if resp.status != 200:
                    error = await resp.json()
                    return f"Error en generación: {error.get('message', 'Error desconocido')}"
                
                data = await resp.json()
                image_data = base64.b64decode(data["artifacts"][0]["base64"])
                file_path = f"generated_{int(time.time())}.png"
                with open(file_path, "wb") as f:
                    f.write(image_data)
                return file_path
    except Exception as e:
        logger.error(f"Error generando imagen: {str(e)}")
        return f"Error: {str(e)}"

# ----------------- CHAT CON OPENAI -----------------
async def chat_with_groq(message: str) -> str:
    """Usa Groq para respuestas rápidas con modelos como Llama 3"""
    if not GROQ_API_KEY:
        return "🔑 Configura GROQ_API_KEY en tus variables de entorno"
    
    url = "https://api.groq.com/openai/v1/chat/completions"
    headers = {
        "Authorization": f"Bearer {GROQ_API_KEY}",
        "Content-Type": "application/json"
    }
    payload = {
        "model": "llama3-70b-8192",  # Modelo recomendado (gratis)
        "messages": [{
            "role": "system",
            "content": "Eres un bot de Discord divertido y útil. Responde de forma concisa."
        }, {
            "role": "user",
            "content": message
        }],
        "temperature": 0.7,
        "max_tokens": 150
    }
    
    try:
        async with aiohttp.ClientSession() as session:
            async with session.post(url, headers=headers, json=payload) as resp:
                if resp.status != 200:
                    error = await resp.json()
                    return f"❌ Error en Groq: {error.get('error', {}).get('message', 'Intenta más tarde')}"
                
                data = await resp.json()
                return data["choices"][0]["message"]["content"]
    except Exception as e:
        return f"⚠️ Error de conexión: {str(e)}"
# ----------------- EVENTOS DEL BOT -----------------
@bot.event
async def on_ready():
    logger.info(f"Bot conectado como {bot.user.name} (ID: {bot.user.id})")
    init_db()
    await tree.sync()
    revive_check.start()

@bot.event
async def on_message(message):
    if message.author == bot.user:
        return
    
    if bot.user.mentioned_in(message):
        # Usa chat_with_groq en lugar de chat_with_ai
        response = await chat_with_groq(message.content)
        await message.reply(response, mention_author=True)
    
    await bot.process_commands(message)

# ----------------- COMANDOS -----------------
@tree.command(name="imagine", description="Genera una imagen a partir de un texto")
async def imagine(interaction: discord.Interaction, prompt: str):
    await interaction.response.defer()
    image_path = await generate_image(prompt)
    
    if image_path.endswith('.png'):
        await interaction.followup.send(file=discord.File(image_path))
        os.remove(image_path)  # Limpiar archivo
    else:
        await interaction.followup.send(image_path)

@tree.command(name="chat", description="Habla directamente con el bot")
async def chat(interaction: discord.Interaction, mensaje: str):
    await interaction.response.defer()
    response = await chat_with_groq(mensaje)
    await interaction.followup.send(response)

# ----------------- BUCLE REVIVE -----------------
@tasks.loop(seconds=30)
async def revive_check():
    try:
        conn = sqlite3.connect(DB_PATH)
        cur = conn.cursor()
        cur.execute("SELECT guild_id, channel_id, min_sec, max_sec, random_time FROM revive_channels WHERE enabled=1")
        
        for guild_id, channel_id, min_sec, max_sec, random_time in cur.fetchall():
            guild = bot.get_guild(guild_id)
            if not guild:
                continue
                
            channel = guild.get_channel(channel_id)
            if not channel:
                continue

            try:
                last_message = None
                async for msg in channel.history(limit=1):
                    last_message = msg
                    break
                    
                current_time = datetime.now(timezone.utc)
                last_msg_time = last_message.created_at if last_message else current_time
                elapsed = (current_time - last_msg_time).total_seconds()
                
                wait_time = random.randint(min_sec, max_sec) if random_time else min_sec
                if elapsed >= wait_time:
                    cur.execute("SELECT message, role_id FROM revive_messages WHERE guild_id=? AND channel_id=?", (guild_id, channel_id))
                    messages = cur.fetchall()
                    
                    if messages:
                        text, role_id = random.choice(messages)
                        mention = f"<@&{role_id}> " if role_id else ""
                        await channel.send(f"{mention}{text}")
            except Exception as e:
                logger.error(f"Error al obtener historial de mensajes o enviar mensaje revive: {str(e)}")
    except Exception as e:
        logger.error(f"Error en revive_check: {str(e)}")
    finally:
        if conn:
            conn.close()

# ----------------- INICIO -----------------
if __name__ == "__main__":
    logger.info("Iniciando bot...")
    bot.run(TOKEN)