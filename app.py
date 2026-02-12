import re
import json
import time
import random
import string
import os
from flask_cors import CORS
from typing import Dict, List, Optional
from flask import Flask, Response, stream_with_context, request, jsonify
from concurrent.futures import ThreadPoolExecutor
from curl_cffi import requests

app = Flask(__name__)
CORS(app)  # Permite CORS global

CORS(app, resources={r"/*": {"origins": "*"}})


# ============= CONFIGURAÇÃO =============
JSON_DATABASE = "pobreflix_database.json"
UA_CHROME = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"

# Estruturas de dados
movie_database = {}
movie_index = {
    "by_id": {},
    "by_title": {},
    "by_year": {},
    "title_words": set(),
    "all_ids": []
}

# Cache simples em memória
search_cache = {}
video_cache = {}

# Pool de threads
thread_pool = ThreadPoolExecutor(max_workers=10)

# ============= CARREGAMENTO RÁPIDO =============
def load_database():
    """Carrega e indexa o banco de dados"""
    global movie_database, movie_index
    
    try:
        start_time = time.time()
        
        # Carregar JSON
        with open(JSON_DATABASE, 'r', encoding='utf-8') as f:
            movie_database = json.load(f)
        
        # Construir índices
        print("🔍 Construindo índices...")
        
        # Limpar índices
        movie_index = {
            "by_id": {},
            "by_title": {},
            "by_year": {},
            "title_words": set(),
            "all_ids": list(movie_database.keys())
        }
        
        # Indexar filmes
        for movie_id, movie in movie_database.items():
            movie_index["by_id"][movie_id] = movie
            
            # Indexar por título
            title = movie.get('titulo', '').lower()
            words = re.findall(r'\w+', title)
            
            for word in words:
                if len(word) > 2:
                    movie_index["title_words"].add(word)
                    if word not in movie_index["by_title"]:
                        movie_index["by_title"][word] = []
                    movie_index["by_title"][word].append(movie_id)
            
            # Indexar por ano
            year = str(movie.get('ano', ''))
            if year:
                if year not in movie_index["by_year"]:
                    movie_index["by_year"][year] = []
                movie_index["by_year"][year].append(movie_id)
        
        elapsed = time.time() - start_time
        print(f"✅ Banco carregado em {elapsed:.3f}s")
        print(f"📊 {len(movie_database)} filmes | {len(movie_index['title_words'])} palavras indexadas")
        
        return True
    except Exception as e:
        print(f"❌ Erro ao carregar banco: {e}")
        return False

# Carregar ao iniciar
load_database()

# ============= FUNÇÕES DE EXTRACTION =============
def unpack_mixdrop(p, a, c, k, e, d):
    """Função de desempacotamento MixDrop"""
    def baseN(num, b):
        chars = "0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ"
        return "0" if num == 0 else baseN(num // b, b).lstrip("0") + chars[num % b]
    for i in range(c - 1, -1, -1):
        if k[i]: p = re.sub(r"\b" + baseN(i, a) + r"\b", k[i], p)
    return p

def extract_mixdrop(vid_id, token):
    """Extrai URL do vídeo do MixDrop"""
    session = requests.Session(impersonate="chrome110")
    session.headers.update({"User-Agent": UA_CHROME})
    
    try:
        url_pobre = f"https://www.pobreflixtv.uk/e/redirect.php?sv=mixdrop&id={vid_id}&token={token}"
        res_redir = session.get(url_pobre, headers={"Referer": "https://www.pobreflixtv.uk/"}, allow_redirects=True)
        
        if "mixdrop" not in res_redir.url and "md3b0j6hj" not in res_redir.url:
            match = re.search(r'window\.location\.href\s*=\s*["\']([^"\']+)["\']', res_redir.text)
            if match:
                res_redir = session.get(match.group(1))

        slug_match = re.search(r"/(?:e|f)/([a-zA-Z0-9]+)", res_redir.url)
        if not slug_match: return None, None, None
        slug = slug_match.group(1)

        embed_url = f"https://md3b0j6hj.com/e/{slug}"
        res_embed = session.get(embed_url, headers={"Referer": "https://www.pobreflixtv.uk/"})

        packed = re.search(r"eval\(function\(p,a,c,k,e,d\).+?\}\((.+?)\)\)", res_embed.text)
        if not packed: return None, None, None
        
        args = packed.group(1).split(",")
        js_unpacked = unpack_mixdrop(args[0], int(args[1]), int(args[2]), args[3].strip("'").split("|"), 0, {})
        
        wurl_match = re.search(r'(?:wurl|videoSrc)\s*=\s*"([^"]+)"', js_unpacked)
        if not wurl_match: return None, None, None
        
        video_url = wurl_match.group(1)
        if video_url.startswith("//"): video_url = "https:" + video_url
        
        return video_url, embed_url, session

    except Exception as e:
        print(f"Erro MixDrop: {e}")
        return None, None, None

def extract_doodstream(vid_id, token):
    """Extrai URL do vídeo do Doodstream"""
    session = requests.Session(impersonate="chrome110")
    session.headers.update({"User-Agent": UA_CHROME})

    try:
        url_pobre = f"https://www.pobreflixtv.uk/e/redirect.php?sv=doodstream&id={vid_id}&token={token}"
        res_redir = session.get(url_pobre, headers={"Referer": "https://www.pobreflixtv.uk/"}, allow_redirects=True)
        
        embed_url = res_redir.url
        
        if "/d/" in embed_url:
            embed_url = embed_url.replace("/d/", "/e/")
        
        res_embed = session.get(embed_url, headers={"Referer": "https://www.pobreflixtv.uk/"})
        
        match = re.search(r"\$\.get\('\/pass_md5\/([^']+)'", res_embed.text)
        if not match:
            match = re.search(r"\$\.ajax\(['\"]/pass_md5/([^'\"]+)['\"]", res_embed.text)
        
        if not match:
            return None, None, None
        
        pass_path = match.group(1)
        token_dood = pass_path.split('/')[-1]
        
        domain_match = re.search(r'https?://([^/]+)', embed_url)
        if not domain_match:
            return None, None, None
        
        domain = domain_match.group(1)
        pass_url = f"https://{domain}/pass_md5/{pass_path}"
        
        headers_pass = {
            "User-Agent": UA_CHROME,
            "Referer": embed_url,
            "X-Requested-With": "XMLHttpRequest",
            "Accept": "*/*"
        }
        
        res_pass = session.get(pass_url, headers=headers_pass, timeout=10)
        
        if not res_pass.text:
            return None, None, None
        
        random_str = ''.join(random.choices(string.ascii_letters + string.digits, k=10))
        timestamp = int(time.time() * 1000)
        video_url = f"{res_pass.text}{random_str}?token={token_dood}&expiry={timestamp}"
        
        return video_url, embed_url, session

    except Exception as e:
        print(f"Erro Doodstream: {e}")
        return None, None, None

# ============= BUSCA RÁPIDA =============
def search_movies_fast(query: str, limit: int = 50) -> List[Dict]:
    """Busca rápida com índices invertidos"""
    query = query.lower().strip()
    if not query or len(query) < 2:
        return []
    
    # Verificar cache
    cache_key = f"search:{query}:{limit}"
    if cache_key in search_cache:
        return search_cache[cache_key]
    
    start_time = time.time()
    
    # Dividir query em palavras
    query_words = re.findall(r'\w+', query)
    results = []
    
    if len(query_words) > 1:
        # Busca por múltiplas palavras
        word_movies = {}
        for word in query_words:
            if word in movie_index["by_title"]:
                for movie_id in movie_index["by_title"][word]:
                    word_movies[movie_id] = word_movies.get(movie_id, 0) + 1
        
        # Filmes que contêm todas as palavras
        movie_ids = [mid for mid, count in word_movies.items() if count == len(query_words)]
    else:
        # Busca por palavra única
        word = query_words[0]
        if word in movie_index["by_title"]:
            movie_ids = movie_index["by_title"][word]
        else:
            # Busca parcial
            movie_ids = []
            for title_word in movie_index["title_words"]:
                if word in title_word:
                    movie_ids.extend(movie_index["by_title"][title_word])
    
    # Remover duplicados e limitar
    movie_ids = list(dict.fromkeys(movie_ids))[:limit * 2]
    
    # Coletar informações
    for movie_id in movie_ids[:limit]:
        movie = movie_database.get(movie_id)
        if movie:
            results.append({
                "id": movie_id,
                "titulo": movie.get("titulo", ""),
                "ano": movie.get("ano", ""),
                "players": movie.get("players", {}),
                "data_scraping": movie.get("data_scraping", "")
            })
    
    # Ordenar por relevância
    results.sort(key=lambda x: (
        x["titulo"].lower().startswith(query),
        -len(x.get("players", {}).get("mixdrop", [])),
        x["titulo"].lower()
    ), reverse=True)
    
    elapsed = time.time() - start_time
    print(f"🔍 Busca '{query}' em {elapsed:.3f}s: {len(results)} resultados")
    
    # Cache por 1 minuto
    search_cache[cache_key] = results
    return results

# ============= ROTAS DA API =============
@app.route('/')
def api_home():
    return jsonify({
        "api": "PobreFlix API",
        "version": "1.0.0",
        "status": "online",
        "movies": len(movie_database),
        "endpoints": [
            "/api/movies/random",
            "/api/search?q=query",
            "/api/movies/top",
            "/api/movie/<id>",
            "/api/movie/<id>/players",
            "/api/stats",
            "/video_stream?sv=server&id=id&token=token"
        ]
    })

@app.route('/api/movies/random')
def get_random_movies():
    """Retorna filmes aleatórios"""
    try:
        limit = min(int(request.args.get('limit', 24)), 100)
        
        if not movie_index["all_ids"]:
            return jsonify([])
        
        # Selecionar aleatórios
        if len(movie_index["all_ids"]) > limit:
            random_ids = random.sample(movie_index["all_ids"], limit)
        else:
            random_ids = movie_index["all_ids"]
        
        # Coletar informações
        movies = []
        for movie_id in random_ids[:limit]:
            movie = movie_database.get(movie_id)
            if movie:
                movies.append({
                    "id": movie_id,
                    "titulo": movie.get("titulo", ""),
                    "ano": movie.get("ano", ""),
                    "players": movie.get("players", {}),
                    "data_scraping": movie.get("data_scraping", "")
                })
        
        return jsonify(movies)
    
    except Exception as e:
        print(f"Erro em /api/movies/random: {e}")
        return jsonify([])

@app.route('/api/search')
def search_movies():
    """Busca filmes"""
    query = request.args.get('q', '').strip()
    limit = min(int(request.args.get('limit', 50)), 100)
    
    if not query or len(query) < 2:
        return jsonify([])
    
    results = search_movies_fast(query, limit)
    return jsonify(results[:limit])

@app.route('/api/movies/top')
def get_top_movies():
    """Retorna filmes com mais links"""
    try:
        limit = min(int(request.args.get('limit', 24)), 100)
        
        # Calcular número total de links por filme
        movies_with_links = []
        for movie_id, movie in movie_database.items():
            total_links = len(movie.get('players', {}).get('mixdrop', [])) + \
                         len(movie.get('players', {}).get('doodstream', []))
            if total_links > 0:
                movies_with_links.append((total_links, movie_id, movie))
        
        # Ordenar por número de links
        movies_with_links.sort(key=lambda x: x[0], reverse=True)
        
        # Preparar resposta
        movies = []
        for _, movie_id, movie in movies_with_links[:limit]:
            movies.append({
                "id": movie_id,
                "titulo": movie.get("titulo", ""),
                "ano": movie.get("ano", ""),
                "players": movie.get("players", {}),
                "data_scraping": movie.get("data_scraping", ""),
                "total_links": len(movie.get('players', {}).get('mixdrop', [])) + \
                              len(movie.get('players', {}).get('doodstream', []))
            })
        
        return jsonify(movies)
    
    except Exception as e:
        print(f"Erro em /api/movies/top: {e}")
        return jsonify([])

@app.route('/api/movie/<movie_id>')
def get_movie_details(movie_id):
    """Retorna detalhes de um filme"""
    movie = movie_database.get(movie_id)
    
    if not movie:
        return jsonify({"error": "Filme não encontrado"}), 404
    
    return jsonify({
        "id": movie_id,
        "titulo": movie.get("titulo", ""),
        "ano": movie.get("ano", ""),
        "players": movie.get("players", {}),
        "data_scraping": movie.get("data_scraping", "")
    })

@app.route('/api/movie/<movie_id>/players')
def get_movie_players(movie_id):
    """Retorna players de um filme"""
    movie = movie_database.get(movie_id)
    
    if not movie:
        return jsonify({"error": "Filme não encontrado"}), 404
    
    players = []
    
    # MixDrop
    if movie.get('players', {}).get('mixdrop'):
        for player in movie['players']['mixdrop']:
            players.append({
                "label": player['label'],
                "sv": "mixdrop",
                "id": player['id'],
                "token": player['token']
            })
    
    # Doodstream
    if movie.get('players', {}).get('doodstream'):
        for player in movie['players']['doodstream']:
            players.append({
                "label": player['label'],
                "sv": "doodstream",
                "id": player['id'],
                "token": player['token']
            })
    
    return jsonify(players)

@app.route('/api/stats')
def get_stats():
    """Estatísticas do catálogo"""
    total_movies = len(movie_database)
    
    # Contar links
    mixdrop_count = 0
    doodstream_count = 0
    for movie in movie_database.values():
        mixdrop_count += len(movie.get('players', {}).get('mixdrop', []))
        doodstream_count += len(movie.get('players', {}).get('doodstream', []))
    
    # Filmes por ano
    years = {}
    for movie in movie_database.values():
        year = movie.get('ano', 'Desconhecido')
        years[year] = years.get(year, 0) + 1
    
    return jsonify({
        "total_movies": total_movies,
        "total_links": mixdrop_count + doodstream_count,
        "mixdrop_links": mixdrop_count,
        "doodstream_links": doodstream_count,
        "years": years,
        "index_stats": {
            "words_indexed": len(movie_index["title_words"]),
            "years_indexed": len(movie_index["by_year"])
        }
    })

@app.route('/api/reload')
def reload_database():
    """Recarrega o banco de dados"""
    success = load_database()
    return jsonify({
        "success": success, 
        "count": len(movie_database),
        "timestamp": time.time()
    })

@app.route('/video_stream')
def video_stream():
    """Stream de vídeo"""
    sv = request.args.get('sv')
    vid_id = request.args.get('id')
    token = request.args.get('token')
    
    if not all([sv, vid_id, token]):
        return "Parâmetros inválidos", 400
    
    # Verificar cache
    cache_key = f"video:{sv}:{vid_id}:{token}"
    if cache_key in video_cache:
        video_url, referer, cached_time = video_cache[cache_key]
        # Cache válido por 10 minutos
        if time.time() - cached_time < 600:
            session = requests.Session(impersonate="chrome110")
            session.headers.update({"User-Agent": UA_CHROME})
        else:
            del video_cache[cache_key]
            video_url = referer = None
    else:
        video_url = referer = None
    
    # Extrair URL se não estiver em cache
    if not video_url:
        if sv == "mixdrop":
            video_url, referer, session = extract_mixdrop(vid_id, token)
        elif sv == "doodstream":
            video_url, referer, session = extract_doodstream(vid_id, token)
        else:
            return "Servidor inválido", 400
        
        if video_url and referer:
            video_cache[cache_key] = (video_url, referer, time.time())
    
    if not video_url or not session:
        return "Erro ao extrair link do vídeo", 500
    
    try:
        req_headers = {
            "User-Agent": UA_CHROME,
            "Referer": referer,
            "Accept": "*/*",
            "Accept-Language": "pt-BR,pt;q=0.9,en-US;q=0.8,en;q=0.7",
            "Accept-Encoding": "identity",
            "Connection": "keep-alive"
        }
        
        if request.headers.get("Range"):
            req_headers["Range"] = request.headers.get("Range")
        
        upstream_res = session.get(video_url, headers=req_headers, stream=True, timeout=30)
        
        def generate():
            for chunk in upstream_res.iter_content(chunk_size=512 * 1024):
                if chunk: 
                    yield chunk
        
        resp = Response(stream_with_context(generate()), status=upstream_res.status_code)
        
        resp.headers.add('Accept-Ranges', 'bytes')
        resp.headers.add('Cache-Control', 'no-cache')
        
        copy_headers = ['Content-Type', 'Content-Length', 'Content-Range']
        for h in copy_headers:
            if h in upstream_res.headers:
                resp.headers[h] = upstream_res.headers[h]
        
        return resp

    except Exception as e:
        print(f"Erro no streaming: {e}")
        return "Erro de conexão com o vídeo", 502

if __name__ == '__main__':
    # O Render injeta automaticamente uma variável de ambiente chamada PORT
    port = int(os.environ.get("PORT", 5000))
    
    print("=" * 60)
    print("🚀 POBREFLIX API - AMBIENTE DE PRODUÇÃO")
    print("=" * 60)
    print(f"📁 Filmes carregados: {len(movie_database)}")
    print(f"🔗 Porta configurada: {port}")
    print("=" * 60)
    
    # Em produção (Render), o Gunicorn costuma assumir, 
    # mas manter isso aqui permite testes locais.
    app.run(host='0.0.0.0', port=port, threaded=True, debug=False