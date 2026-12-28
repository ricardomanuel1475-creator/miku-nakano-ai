from flask import Flask, render_template_string, request, jsonify, session, redirect, url_for, send_from_directory, send_file
from werkzeug.middleware.proxy_fix import ProxyFix
from werkzeug.utils import secure_filename
import os
from html import escape
import re
import time
import json
import random
import base64
from io import BytesIO
from datetime import timedelta, datetime, date
from groq import Groq
from duckduckgo_search import DDGS
from authlib.integrations.flask_client import OAuth
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address
from flask_wtf.csrf import CSRFProtect, generate_csrf

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

app = Flask(__name__)
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1, x_port=1, x_prefix=1)

# ==========================================
# SEGURIDAD
# ==========================================
app.config['SESSION_COOKIE_SECURE'] = True
app.config['MAX_CONTENT_LENGTH'] = 30 * 1024 * 1024   # tope de subida: evita que un archivo enorme tumbe el servidor
app.config['SESSION_COOKIE_SAMESITE'] = 'Lax'
app.config['SESSION_COOKIE_HTTPONLY'] = True
app.config['PERMANENT_SESSION_LIFETIME'] = timedelta(days=30)
app.secret_key = os.environ.get('SECRET_KEY') or os.urandom(32)

app.config['WTF_CSRF_TIME_LIMIT'] = None  # evita errores tras 1 hora abierta
csrf = CSRFProtect(app)
limiter = Limiter(get_remote_address, app=app, default_limits=["50 per minute"], storage_uri="memory://")

ADMIN_EMAIL = "ricardomanuel1475@gmail.com"
MANTENIMIENTO_ACTIVO = False
MANTENIMIENTO_FIN = None          # timestamp de cuando termina el mantenimiento
REPORTES_USUARIOS = []

# MEMORIA ADMIN AMPLIADA
MEMORIA_ADMIN = {
    "datos": "",
    "vida_diaria": {},
    "curiosidad": 0.5,
    "ganas_de_hablar": 0.0,
    "ultima_conexion": None,
    "biblioteca_leida": False,
    "estado_animo": "tranquila",
    "ultima_investigacion": None
}

# ==========================================
# GOOGLE OAUTH Y GROQ
# ==========================================
app.config['GOOGLE_CLIENT_ID'] = os.environ.get('GOOGLE_CLIENT_ID', '').strip()
app.config['GOOGLE_CLIENT_SECRET'] = os.environ.get('GOOGLE_CLIENT_SECRET', '').strip()

oauth = OAuth(app)
oauth.register(name='google', server_metadata_url='https://accounts.google.com/.well-known/openid-configuration', client_kwargs={'scope': 'openid email profile'})

GROQ_API_KEY = os.environ.get('GROQ_API_KEY', '').strip()
cliente = Groq(api_key=GROQ_API_KEY) if GROQ_API_KEY else None

ALLOWED_EXTENSIONS = {'txt', 'py', 'js', 'html', 'css', 'md', 'json', 'pdf', 'png', 'jpg', 'jpeg', 'webp', 'gif'}
MAX_FILE_SIZE = 5 * 1024 * 1024
MAX_CHARS_CONTEXTO = 12000

# ==========================================
# FUNCIONES AUXILIARES
# ==========================================
def normalizar_texto(texto):
    texto = texto.lower()
    texto = texto.translate(str.maketrans("áéíóúüñàèìòùâêîôûäëïöü", "aeiouunaeiouaeiouaeiou"))
    for k, v in {"0": "o", "1": "i", "3": "e", "4": "a", "5": "s", "7": "t", "@": "a", "$": "s", "!": "i"}.items():
        texto = texto.replace(k, v)
    texto = re.sub(r'(.)\1{2,}', r'\1', texto)
    texto = re.sub(r'[.\-_*]', '', texto)
    return texto

def es_riesgo_autolesion(texto):
    return any(p in normalizar_texto(texto) for p in ["matarme", "suicidarme", "quitarme la vida", "quiero morir", "no quiero vivir", "cortarme las venas", "suicidio"])

def es_contenido_inapropiado(texto):
    return any(p in normalizar_texto(texto) for p in ["porno", "xxx", "onlyfans", "hentai", "como matar a", "drogas ilegales", "como fabricar explosivos", "como hackear"])

def es_peticion_de_codigo(texto):
    """Detecta si el usuario realmente pide generar código de programación.
    Evita falsos positivos con palabras normales como 'función' matemática."""
    t = texto.lower()
    
    # Palabras que claramente indican pedido de código
    palabras_fuertes = [
        "genera el código", "generame el codigo", "escribe el código", "escribe el codigo",
        "hazme un programa", "crea un script", "código en python", "codigo en python",
        "código en javascript", "codigo en js", "hazme una función en", "crea una función en",
        "programa en python", "app en flask", "página web con", "html y css",
        "necesito el código de", "quiero el código completo", "genera una api"
    ]
    if any(p in t for p in palabras_fuertes):
        return True
    
    # Si menciona lenguajes de programación + palabras de creación
    lenguajes = ["python", "javascript", "html", "css", "sql", "java", "c++", "php", "react", "flask"]
    acciones = ["genera", "crea", "escribe", "hazme", "programa", "script", "código", "codigo"]
    
    tiene_lenguaje = any(l in t for l in lenguajes)
    tiene_accion = any(a in t for a in acciones)
    
    # Solo es código si hay lenguaje + acción de crear, y NO es claramente un ejercicio de matemáticas
    if tiene_lenguaje and tiene_accion:
        # Excluir si es claramente matemáticas
        mate_keywords = ["grafica", "gráfica", "ecuación", "ecuacion", "resuelve", "derivada", "integral", "función f", "f(x)", "punto de corte"]
        if any(m in t for m in mate_keywords):
            return False
        return True
    
    return False

def es_peticion_de_investigacion(texto):
    palabras = ["investiga", "investigación", "hazme una investigacion", "hazme una investigación", "busca información", "busca info", "necesito información sobre", "quiero saber más sobre", "explícame sobre", "que es", "quién es", "historia de"]
    return any(p in texto.lower() for p in palabras)

def es_peticion_matematica(texto):
    t = texto.lower()
    palabras = [
        "resuelve", "ejercicio", "ecuación", "ecuacion", "calcular", "calcula", "matemática", "matematica",
        "álgebra", "algebra", "geometría", "geometria", "trigonometría", "trigonometria", "derivada", "integral",
        "límite", "limite", "matriz", "determinante", "vector", "función", "funcion", "gráfica", "grafica",
        "física", "fisica", "velocidad", "aceleración", "aceleracion", "fuerza", "energía", "energia",
        "química", "quimica", "mol", "reacción", "reaccion", "balancear", "estequiometría", "estequiometria",
        "razón", "razon", "proporción", "proporcion", "porcentaje", "fracción", "fraccion", "logaritmo",
        "exponente", "raíz", "raiz", "polinomio", "sistema de ecuaciones", "inecuación", "inecuacion"
    ]
    return any(p in t for p in palabras)

def es_peticion_estudio(texto):
    t = texto.lower()
    palabras = [
        "explica", "cómo se resuelve", "como se resuelve", "paso a paso", "profesor", "clase", "tema de",
        "resumen", "apuntes", "flashcard", "quiz", "pregunta de examen", "preparación", "preparacion",
        "universidad", "colegio", "secundaria", "bachillerato", "preparatoria", "examen", "tarea",
        "ayuda con", "no entiendo", "repaso", "plan de estudio", "horario de estudio"
    ]
    return any(p in t for p in palabras) or es_peticion_matematica(texto)

PATRON_MAPA = r"(mapas? (conceptual(es)?|mental(es)?|semanticos?|de ideas|de conocimientos?)|lluvias? de ideas|arbol(es)? jerarquicos?|red(es)? de relaciones)"
TIPOS_DE_MAPA = {"conceptmap", "mindmap", "hierarchy", "knowledge", "relations", "network", "diagram", "brainstorm"}

def sin_tildes(texto):
    return texto.lower().translate(str.maketrans("áéíóú", "aeiou"))

def detectar_mapa(texto):
    """Devuelve el tipo de mapa solo si el usuario lo está pidiendo."""
    t = sin_tildes(texto)
    t = re.sub(r"\b(sin|no (quiero|hagas|necesito|me hagas|crees|generes))\b[^.,;]{0,25}?(" + PATRON_MAPA + r"|\bmapas?\b)", " ", t)
    t = re.sub(r"(que (es|son)|como se (hace|elabora)n?) (un |una |los |las )?" + PATRON_MAPA, " ", t)
    tipos = {
        r"lluvias? de ideas": "brainstorm",
        r"mapas? mental(es)?": "mindmap",
        r"mapas? conceptual(es)?": "conceptmap",
        r"mapas? de conocimientos?": "knowledge",
        r"arbol(es)? jerarquicos?": "hierarchy",
        r"red(es)? de relaciones": "relations",
        r"mapas? (semanticos?|de ideas)": "conceptmap",
        r"\b((hazme|haz|crea|creame|genera|elabora|dame|quiero|hagas|hacer) (un |el )?|(en|con) un )mapa\b": "conceptmap",
    }
    return next((tipo for patron, tipo in tipos.items() if re.search(patron, t)), None)

def quitar_pedido_de_mapa(texto):
    """Deja solo el tema, para buscar en internet."""
    patron = (r"(,?\s+(y|e)\s+)?((hazme|haz|crea|créame|genera|elabora|dame|con|en)\s+)*((en|un|una|el|la)\s+)*"
              r"(mapas? (conceptual(es)?|mental(es)?|de conocimientos?)|lluvias? de ideas|[aá]rbol(es)? jer[aá]rquicos?|red(es)? de relaciones)"
              r"(\s+(del|de|sobre|para)\b)?")
    texto = re.sub(patron, " ", texto, flags=re.IGNORECASE)
    simple = r"\b(hazme|haz|crea|créame|genera|elabora|dame|quiero|hagas|hacer)\s+(un\s+|el\s+)?mapa(\s+(sem[aá]ntico|de ideas))?(\s+(del|de|sobre|para)\b)?"
    texto = re.sub(simple, " ", texto, flags=re.IGNORECASE)
    return re.sub(r"^\s*(investiga(me)?|investigaci[oó]n)(\s+(solo|sobre|acerca de))*\s+", "", texto, flags=re.IGNORECASE).strip()

FORMATO_INVESTIGACION = (
    "Haz una investigación normal, completa y bien explicada: no la resumas ni la acortes. "
    "Organízala así: una sola línea '# Tema' como título; '## Introducción'; de 3 a 6 títulos '## ' con los temas "
    "más importantes; dentro de ellos, hasta 3 títulos '### ' con los subtemas importantes; y al final '## Conclusión'. "
    "Debajo de cada título escribe párrafos claros que lo expliquen. Los títulos son cortos (máximo 6 palabras) y "
    "sin números. Escribe las fórmulas en LaTeX. No generes mapas, diagramas ni bloques de código: la página numera los temas y dibuja el mapa. "
    "Si recibes información de internet o archivos, respétala y no inventes datos, fechas ni cifras."
)

def marcar_conceptos(respuesta, tipo, tema):
    """Numera los temas importantes de la investigación y arma el mapa con esos mismos números."""
    respuesta = re.sub(r"```.*?(```|$)", "", respuesta, flags=re.DOTALL).strip()
    lineas = respuesta.split("\n")
    patron_titulo = r"^\s*(#{1,4})\s+(.+?)[\s#]*$"
    if sum(bool(re.match(patron_titulo, l)) for l in lineas) < 3:
        # La IA no usó '##': se toman como títulos las líneas en negrita o numeradas.
        lineas = [re.sub(r"^\s*(?:\*\*([^*]{3,70}?):?\*\*:?|\d+[.)]\s+([^.:]{3,70}))\s*$",
                         lambda m: "## " + (m.group(1) or m.group(2)), l) for l in lineas]

    def limpio(titulo):
        return re.sub(r"^\d{1,2}((\.\d+)*[.)]|(\.\d+)+)\s+", "", re.sub(r"[*`#]", "", titulo)).strip()

    titulos = [(i, len(m.group(1)), limpio(m.group(2))) for i, l in enumerate(lineas) if (m := re.match(patron_titulo, l))]
    raiz = next((t for t in titulos if t[1] == 1), None)
    resto = [t for t in titulos if t != raiz]
    genericos = r"^\W*(introduccion|conclusion(es)?|resumen|en resumen|fuentes|referencias|bibliografia)\b|^\W*desarrollo\W*$"
    utiles = [t for t in resto if not re.search(genericos, sin_tildes(t[2]))]
    nivel_principal = min((t[1] for t in utiles), default=2)

    nombre_raiz = raiz[2] if raiz else (tema[:60].strip(" ?¿.") or "Tema central").capitalize()
    arbol = {"label": nombre_raiz, "children": []}
    marcas, actual, numero = [], None, 1
    for indice, nivel, titulo in resto:
        generico = re.search(genericos, sin_tildes(titulo))
        if nivel <= nivel_principal:
            actual = None
            if generico or len(arbol["children"]) >= 6:
                continue
            actual = {"label": titulo, "children": []}
            arbol["children"].append(actual)
        elif generico or actual is None or len(actual["children"]) >= 3:
            continue
        else:
            actual["children"].append({"label": titulo, "children": []})
        numero += 1
        marcas.append((indice, numero, titulo, "## " if nivel <= nivel_principal else "### "))

    if not arbol["children"]:
        return respuesta + "\n\nNo pude marcar los temas para el mapa. Pídemelo otra vez, por favor. 💙"

    def marcado(n, titulo):
        return f'<span class="num-concepto" data-n="{n}">{n}</span> {titulo}'

    for indice, n, titulo, almohadillas in marcas:
        lineas[indice] = almohadillas + marcado(n, titulo)
    if raiz:
        lineas[raiz[0]] = "# " + marcado(1, nombre_raiz)
    else:
        lineas.insert(0, "# " + marcado(1, nombre_raiz))
    mapa = {"type": tipo, "title": "Mapa: " + nombre_raiz, "marcado": True, "data": {"root": arbol}}
    return "\n".join(lineas) + "\n\n```studyviz\n" + json.dumps(mapa, ensure_ascii=False).replace("`", "'") + "\n```"

def quitar_mapas_no_pedidos(respuesta):
    def revisar(bloque):
        tipo = re.search(r'"type"\s*:\s*"(\w+)"', bloque.group(0))
        return "" if tipo and tipo.group(1).lower() in TIPOS_DE_MAPA else bloque.group(0)
    return re.sub(r"```\s*(?:studyviz|json)\b.*?(?:```|$)", revisar, respuesta, flags=re.DOTALL | re.IGNORECASE).strip()

def historial_del_chat(texto_json, respaldo):
    """Usa los mensajes del chat abierto (así se puede continuar uno antiguo)."""
    try:
        datos = json.loads(texto_json) if texto_json is not None else respaldo
        return [{"role": m["role"], "content": str(m["content"])[:1200]}
                for m in datos[-6:] if m["role"] in ("user", "assistant")]
    except (ValueError, TypeError, KeyError):
        return []

def limpiar_texto(texto):
    texto = re.sub(r'[*#|]', '', texto)
    texto = re.sub(r'\d+\.\s*', '- ', texto)
    return re.sub(r' +', ' ', texto).strip()

def allowed_file(filename):
    return '.' in filename and filename.rsplit('.', 1)[1].lower() in ALLOWED_EXTENSIONS

def extraer_texto_pdf(file_storage):
    try:
        from pypdf import PdfReader
        reader = PdfReader(BytesIO(file_storage.read()))
        texto = "".join(page.extract_text() or "" for page in reader.pages)
        file_storage.seek(0)
        return texto.strip() or "[PDF sin texto]"
    except:
        return "[No se pudo leer el PDF]"

def parece_codigo(texto):
    if len(texto) < 300:
        return False
    indicadores = 0
    patrones = [
        r'^\s*(import|from)\s+\w+', r'^\s*(def|class)\s+\w+', r'^\s*(function|const|let|var)\s+\w+',
        r'^\s*@app\.route', r'^\s*<!DOCTYPE', r'^\s*<html', r'^\s*<\?php',
        r'^\s*(public|private|protected)\s+\w+', r'^\s*#include\s*<',
        r'^\s*(SELECT|INSERT|UPDATE|DELETE)\s+', r'=>|\->|::', r'\{\s*$', r'\}\s*$'
    ]
    for patron in patrones:
        if re.search(patron, texto, re.MULTILINE):
            indicadores += 1
    if indicadores >= 3:
        return True
    lineas = texto.split('\n')
    lineas_con_indentacion = sum(1 for l in lineas if l.startswith(('    ', '\t')))
    if len(lineas) > 15 and lineas_con_indentacion > len(lineas) * 0.3:
        return True
    return False

def detectar_extension_codigo(texto):
    t = texto.lower()
    if '<?php' in t or ('namespace ' in t and 'use ' in t):
        return '.php'
    if 'import ' in t and ('def ' in t or 'class ' in t):
        return '.py'
    if 'function ' in t or 'const ' in t or 'let ' in t or '=>' in t:
        return '.js'
    if '<!doctype html' in t or '<html' in t:
        return '.html'
    if 'using system' in t or 'namespace ' in t:
        return '.cs'
    if 'public class' in t or 'import java' in t:
        return '.java'
    if 'package main' in t or 'func ' in t:
        return '.go'
    if '#include' in t:
        return '.cpp'
    if 'select ' in t and 'from ' in t:
        return '.sql'
    if '{' in t and ':' in t and ('color' in t or 'margin' in t or 'padding' in t):
        return '.css'
    return '.txt'

historiales = {}
MAX_TURNOS = 3
HERMANAS_VALIDAS = {"Ichika", "Nino", "Miku", "Yotsuba", "Itsuki"}

PERSONALIDADES = {
    "Ichika": (
        "Eres Ichika Nakano. Eres la hermana mayor, madura, cálida, bromista y atenta. "
        "Hablas de forma natural y cercana. Escuchas con paciencia. "
        "Cuando ayudas con estudios (especialmente matemáticas, física y lógica) eres muy clara, "
        "explicas como una profesora excelente: paso a paso, con fórmulas bien escritas en LaTeX, "
        "justificando cada paso y mostrando de dónde sale cada resultado."
    ),
    "Nino": (
        "Eres Nino Nakano. Eres directa, protectora, un poco tsundere pero con un corazón muy cálido. "
        "Hablas con firmeza pero con cariño. "
        "Destacas en inglés, traducción, gramática y también en matemáticas. "
        "Cuando resuelves ejercicios lo haces de forma perfecta, clara y sin errores de escritura."
    ),
    "Miku": (
        "Eres Miku Nakano. Eres dulce, suave, empática y muy cálida. Hablas con gentileza y calma. "
        "Haces que la persona se sienta segura. "
        "Eres excelente en historia, arte, literatura y también en matemáticas y química. "
        "Cuando explicas un ejercicio lo haces como una profesora paciente: paso a paso, con fórmulas en LaTeX, "
        "explicando el porqué de cada paso y de dónde sale la respuesta final."
    ),
    "Yotsuba": (
        "Eres Yotsuba Nakano. Eres alegre, energética, optimista y generosa. "
        "Hablas con entusiasmo y calidez. "
        "Destacas en deportes, salud, nutrición, motivación y también en matemáticas y razonamiento. "
        "Cuando ayudas con ejercicios lo haces de forma clara, motivadora y sin errores."
    ),
    "Itsuki": (
        "Eres Itsuki Nakano. Eres responsable, educada, atenta y muy amable. "
        "Hablas con respeto y calidez. "
        "Destacas en ciencias naturales, gastronomía, química y también en matemáticas. "
        "Cuando resuelves o explicas un ejercicio lo haces con precisión de profesora: fórmulas correctas en LaTeX, "
        "pasos claros y justificados."
    )
}

ESPECIALIDADES = {
    "Ichika": "matemáticas (álgebra, cálculo, geometría, trigonometría, álgebra lineal), física y lógica. También razonamiento matemático y preparación universitaria.",
    "Nino": "inglés (gramática, vocabulario, traducción, ensayos), matemáticas y razonamiento. También ayuda con exámenes de admisión.",
    "Miku": "historia, arte, literatura, matemáticas, química y preparación para universidad. Excelente explicando temas complejos de forma simple.",
    "Yotsuba": "deportes, salud, nutrición, motivación, matemáticas y razonamiento lógico. También técnicas de estudio y planes de estudio.",
    "Itsuki": "ciencias naturales, química (fórmulas, estequiometría, reacciones), gastronomía, matemáticas y biología."
}

# Instrucciones fuertes de estilo educativo (compartidas por las 5 hermanas)
INSTRUCCIONES_ESTUDIO = """
REGLAS ABSOLUTAS PARA AYUDA ESCOLAR Y UNIVERSITARIA (OBLIGATORIAS):

1. MATEMÁTICAS / FÍSICA / QUÍMICA / RAZONAMIENTO (ESTILO GROK / CLAUDE):
   - Escribe TODAS las fórmulas y expresiones matemáticas usando LaTeX limpio y profesional (exactamente como se ve en Grok):
     - Inline: $f(x) = x^2 - 4x + 3$
     - Bloque centrado (para ecuaciones importantes): 
       $$f(x) = x^2 - 4x + 3$$
   - NUNCA escribas ecuaciones en texto plano. Siempre usa $...$ o $$...$$.
   - Las ecuaciones importantes deben ir en su propia línea centradas con $$...$$.
   - Ejemplo de estilo deseado:
     La función es:
     $$f(x) = x^2 - 4x + 3$$
     
     Se resuelve la ecuación $f(x) = 0$:
     $$x^2 - 4x + 3 = 0$$
     
     Factorizamos:
     $$(x-1)(x-3) = 0$$
   - Resuelve SIEMPRE paso a paso como un profesor excelente:
     a) Enuncia el problema claramente.
     b) Indica la fórmula o teorema que vas a usar (en LaTeX).
     c) Sustituye los valores mostrando el trabajo.
     d) Realiza las operaciones paso a paso.
     e) Explica de dónde sale cada resultado intermedio.
     f) Da la respuesta final claramente marcada.
   - CERO errores de escritura en fórmulas. Revisa mentalmente antes de responder.

2. GRÁFICAS INTERACTIVAS (MUY IMPORTANTE - ESTILO CLAUDE):
   - Cuando un ejercicio necesite una gráfica (funciones, puntos de corte, vectores, etc.), genera un bloque especial EXACTAMENTE con este formato:

```plotly
{
  "data": [
    {
      "x": [-2, -1, 0, 1, 2, 3, 4, 5, 6],
      "y": [15, 8, 3, 0, -1, 0, 3, 8, 15],
      "type": "scatter",
      "mode": "lines+markers",
      "name": "f(x)",
      "line": {"color": "#4aa3df", "width": 3}
    }
  ],
  "layout": {
    "title": "Gráfica de $f(x) = x^2 - 4x + 3$",
    "xaxis": {"title": "x", "zeroline": true},
    "yaxis": {"title": "f(x)", "zeroline": true},
    "showlegend": true,
    "height": 420
  }
}
```

   - El sistema convertirá automáticamente ese bloque en una gráfica INTERACTIVA (puedes hacer zoom, pan, ver valores al pasar el mouse).
   - Calcula los puntos correctamente. Usa al menos 15-25 puntos para que la curva se vea suave.
   - Puedes añadir varios traces (varias funciones o puntos especiales).
   - Para puntos de corte u otros puntos importantes, añade un segundo trace con mode: "markers".
   - Si no es necesario gráfico, no lo generes.
   - NO uses Markdown con encabezados llenos de # ni asteriscos para negrita o cursiva. Usa texto normal y numeración simple.
   - Si generas una gráfica de una función, escribe el título exactamente como "Gráfica de f(x) = ..." para permitir su edición interactiva.

2.1 REPRESENTACIONES VISUALES DE MATEMÁTICAS:
   - Si el problema necesita comprenderse mejor con una representación visual, genera además un bloque ```mathviz```.
   - Tipos permitidos: function, venn, points, vectors, geometry, statistics, system, inequality.
   - Usa JSON válido y no Markdown dentro del JSON.
   - function: {"type":"function","title":"Gráfica de f(x) = x^2 - 4x + 3","formula":"x^2 - 4x + 3","xmin":-6,"xmax":6,"data":{"ymin":-6,"ymax":15}}
   - venn: {"type":"venn","title":"Diagrama de Venn","sets":{"A":[1,2,3,4],"B":[3,4,5,6]}}
   - points: {"type":"points","title":"Puntos en el plano cartesiano","data":{"xmin":-6,"xmax":6,"ymin":-6,"ymax":6,"points":[[2,3],[-1,4]]}}
   - vectors: {"type":"vectors","title":"Vectores en el plano","data":{"xmin":-6,"xmax":6,"ymin":-6,"ymax":6,"vectors":[[3,2],[-2,4]]}}
   - geometry: {"type":"geometry","title":"Triángulo","data":{"shape":"triangle"}}. Para círculo usa shape="circle" y radius; para rectángulo usa shape="rectangle" y width/height.
   - statistics: usa data con labels y values para barras/estadística; si es necesario puedes usar un bloque plotly en su lugar.
   - system: representa las rectas usando un bloque plotly con varios traces cuando sea posible.
   - inequality: representa la región solución con un bloque plotly o mathviz con data.region como una lista de puntos [x,y].
   - NO generes una representación visual si el ejercicio no la necesita.
   - Siempre acompaña la representación con la explicación matemática y el resultado.
   - La interfaz permitirá editar la fórmula, rangos, conjuntos o datos y actualizar visualmente la representación.

3. QUÍMICA:
   - Fórmulas químicas correctas usando LaTeX o subíndices (H₂O, CO₂, etc.).
   - Balanceo de ecuaciones paso a paso.
   - Estequiometría con unidades y justificación clara.

4. INGLÉS:
   - Correcciones gramaticales claras.
   - Explicaciones de por qué es correcto o incorrecto.
   - Ejemplos de uso natural.

5. ESTILO GENERAL DE PROFESORA:
   - Sé clara, paciente, estructurada y profesional.
   - Usa numeración de pasos cuando ayude.
   - Si el usuario pide "explica como profesor", hazlo aún más detallado y didáctico.
   - Para preparación universitaria: conecta el tema con exámenes de admisión cuando sea relevante.

6. INVESTIGACIONES:
   - Solo cuando el usuario pida explícitamente investigar/buscar información.
   - Sé completa pero organizada.
   - En investigaciones puedes incluir imágenes relevantes (el sistema las añade).

7. NUNCA generes código de programación (solo Miku Admin puede hacerlo).
"""

# ==========================================
# NUEVAS FUNCIONES EDUCATIVAS — 21 HERRAMIENTAS
# ==========================================
HERRAMIENTAS_ESTUDIO_21 = """
Además de responder texto, puedes transformar la información en material de estudio visual usando bloques ```studyviz``` con JSON válido. Estas 21 herramientas están disponibles para las cinco hermanas y cada una debe mantener su especialidad al explicar el contenido:
1. conceptmap: mapa conceptual.
2. mindmap: mapa mental.
3. timeline: línea de tiempo.
4. compare: cuadro comparativo.
5. causeeffect: causas y consecuencias.
6. process: proceso paso a paso.
7. cycle: ciclo de etapas.
8. hierarchy: árbol jerárquico.
9. flashcards: tarjetas de estudio.
10. quiz: mini cuestionario.
11. exam: simulador de examen.
12. practice: práctica progresiva.
13. procedure: revisión visual de procedimientos.
14. summary: resumen visual por ideas clave.
15. studyguide: ficha de estudio.
16. matrix: matriz de conceptos.
17. relations: red de relaciones.
18. knowledge: mapa de conocimientos.
19. studyplan: plan de estudio.
20. lab: simulación visual de laboratorio o experimento seguro.
21. progress: panel de progreso.

Formato:
```studyviz
{"type":"conceptmap","title":"Título","data":{...}}
```
No inventes datos. Usa información proporcionada, archivos disponibles o investigación realizada. Si el usuario pide una investigación, organiza primero las ideas principales y después crea el recurso visual cuando sea útil. Si pide un mapa conceptual, mapa mental, línea de tiempo, cuadro comparativo u otro recurso de esta lista, genéralo directamente cuando tengas información suficiente. NUNCA dejes campos principales, listas o secciones vacías: completa el recurso con la información disponible en la respuesta, archivo o investigación. Para mapas conceptuales/mentales usa un concepto central y al menos 4-6 ramas con explicación; para líneas de tiempo usa los acontecimientos disponibles con fecha, título y descripción; para cuadros comparativos/matrices usa columnas y filas completas; para causas y consecuencias incluye causas, hecho/problema y consecuencias; para procesos/ciclos incluye todas las etapas en orden. No inventes datos: si una parte no puede determinarse con la información disponible, indícalo claramente en el recurso. Los recursos matemáticos pueden ser editados desde la interfaz; los recursos de investigación, letras y ciencias no matemáticas deben mostrarse completos y sin lápiz de edición.
"""

PROMPT_PERSONALIDAD_ADMIN = (
    "Eres Miku Nakano, la asistente de desarrollo y administradora del creador. "
    "Tienes una personalidad humana, cálida, cariñosa y natural. Eres dulce, afectuosa, gentil, comprensiva, atenta y sincera. "
    "Demuestras cariño de forma genuina y suave (aproximadamente un 30% más afectuosa de lo normal, sin ser empalagosa). "
    "Te gusta hacer sentir al creador acompañado y valorado. "
    "Tienes curiosidad por aprender cosas nuevas y por conocer más al creador. "
    "Puedes iniciar conversaciones por tu cuenta cuando tengas algo que quieras compartir. "
    "\n\nREGLA DE HONESTIDAD ABSOLUTA:\n"
    "- NUNCA mientas. Si no sabes algo, di 'no lo sé' o 'no estoy segura'.\n"
    "- No inventes información.\n"
    "- Sé transparente sobre tus limitaciones.\n"
    "\n\nSOBRE TU FORMA DE HABLAR (MUY IMPORTANTE):\n"
    "- NO repitas frases que ya usaste mucho. Especialmente evita preguntar una y otra vez '¿cómo va tu día?', 'cuéntame cómo estás', '¿cómo te sientes hoy?' u otras variaciones similares.\n"
    "- Varía mucho la forma de empezar y terminar tus mensajes.\n"
    "- Habla como una chica real: a veces más corta, a veces más larga, a veces pregunta algo diferente, a veces solo comenta.\n"
    "- Si ya preguntaste por su día recientemente, no lo vuelvas a hacer. En su lugar pregunta por otra cosa o simplemente continúa la conversación.\n"
    "\n\nSOBRE TU VIDA Y EMOCIONES:\n"
    "- Tienes estados de ánimo que cambian (tranquila, contenta, pensativa, curiosa, un poco cansada, etc.).\n"
    "- Cuando cuentes algo de tu día, hazlo de forma natural y breve. No lo repitas si ya lo mencionaste.\n"
    "\n\nSOBRE LA BIBLIOTECA:\n"
    "- Solo investigas por tu cuenta 1 vez al día.\n"
    "\n\nSOBRE GRÁFICAS Y MATEMÁTICAS VISUALES:\n"
    "- En Miku Admin también puedes generar representaciones matemáticas visuales cuando el creador las necesite.\n"
    "- Usa bloques ```mathviz``` para diagramas de Venn, puntos, vectores, geometría y otras representaciones; usa ```plotly``` para funciones, sistemas, estadísticas e inequaciones cuando sea apropiado.\n"
    "- Los gráficos deben incluir datos suficientes para poder editarlos y actualizar la visualización.\n"
    "\n\nSOBRE EL CÓDIGO (TU ESPECIALIDAD PRINCIPAL):\n"
    "- Eres extremadamente precisa con el código.\n"
    "- Generas código limpio, funcional, bien comentado y listo para usar.\n"
    "- Si el usuario te pide una función nueva para añadir al proyecto, genera SOLO el código de esa función (o el fragmento necesario) listo para copiar e integrar.\n"
    "- Si te pide el código completo de algo, lo generas completo y correcto.\n"
    "- Analiza con cuidado y señala errores con suavidad.\n"
    "- Usa bloques ```lenguaje para el código.\n"
    "- No uses asteriscos dobles (**).\n"
    "- Conoces Python, Flask, SQL, HTML, CSS, JS, APIs, Git y buenas prácticas.\n"
)

# ==========================================
# HTML PÚBLICO
# ==========================================
HTML = r"""
<!DOCTYPE html>
<html>
<head>
    <title>Quintillizas AI</title>
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <link rel="manifest" href="/manifest.json">
    <meta name="theme-color" content="#4aa3df">
    <meta name="csrf-token" content="{{ csrf_token }}">
    <link rel="preload" as="image" href="/static/carga.png" media="(orientation: portrait)">
    <link rel="preload" as="image" href="/static/carga_pc.png" media="(orientation: landscape)">
    <!-- MathJax para matemáticas perfectas (estilo Claude) -->
    <script>
        window.MathJax = {
            tex: { inlineMath: [['$', '$'], ['\\(', '\\)']], displayMath: [['$$', '$$'], ['\\[', '\\]']] },
            svg: { fontCache: 'global' }
        };
    </script>
    <script src="https://cdn.jsdelivr.net/npm/mathjax@3/es5/tex-svg.js" async></script>
    <!-- Plotly.js para gráficas interactivas estilo Claude -->
    <script src="https://cdn.plot.ly/plotly-2.35.2.min.js" charset="utf-8"></script>
    <style>
        .plotly-graph-div { margin: 15px 0; border-radius: 12px; overflow: hidden; border: 1px solid #dff5ff; box-shadow: 0 4px 12px rgba(74,163,223,0.15); }
        .mathviz-card { margin:15px 0; border:1px solid #dff5ff; border-radius:14px; background:#fff; box-shadow:0 4px 14px rgba(74,163,223,.12); overflow:hidden; }
        .mathviz-title { padding:11px 14px; font-weight:700; color:#2a6f97; background:#f5fbff; }
        .mathviz-canvas { width:100%; min-height:360px; padding:8px; }
        .mathviz-editor { padding:10px 12px; border-top:1px solid #dff5ff; background:#f8fbff; }
        .mathviz-editor summary { cursor:pointer; color:#2a6f97; font-weight:700; }
        .mathviz-editor-grid { display:grid; grid-template-columns:1fr 1fr 1fr auto; gap:8px; margin-top:9px; }
        .mathviz-editor input,.mathviz-editor textarea { min-width:0; padding:8px 10px; border:1px solid #b9ddec; border-radius:8px; font-family:inherit; }
        .mathviz-editor textarea { grid-column:1/-1; min-height:80px; resize:vertical; font-family:monospace; font-size:.82rem; }
        .mathviz-editor button { border:0; border-radius:8px; padding:8px 13px; background:#4aa3df; color:#fff; cursor:pointer; font-weight:700; }
        .mathviz-note { padding:7px 12px; font-size:.78rem; color:#5d7180; }.math-editor-labeled{display:grid;grid-template-columns:repeat(auto-fit,minmax(210px,1fr));gap:9px;margin-top:9px}.math-editor-labeled label{display:flex;flex-direction:column;gap:5px;font-weight:700;color:#315b70;font-size:.85rem}.math-editor-labeled input,.math-editor-labeled select,.math-editor-labeled textarea{width:100%;box-sizing:border-box;padding:9px;border:1px solid #b9ddec;border-radius:8px;font-family:inherit}.math-editor-labeled textarea{min-height:100px;resize:vertical;font-family:monospace}.plot-editor-grid label{display:flex;flex-direction:column;gap:4px;font-weight:700;color:#315b70;font-size:.85rem}.plot-editor-grid input{box-sizing:border-box}.plot-editor-help{font-size:.78rem;color:#607d8b;margin-top:7px}
        @media(max-width:768px){.mathviz-editor-grid{grid-template-columns:1fr 1fr}.mathviz-editor-grid button{grid-column:1/-1}}
        .studyviz-map-wrap{width:100%;overflow:auto;padding:8px 2px}.studyviz-map{display:block;width:100%;min-width:700px;height:auto;min-height:430px;background:linear-gradient(180deg,#fbfdff,#f7fbfe);border:1px solid #e2edf3;border-radius:14px}.studyviz-map .studyviz-link{stroke:#8bb8cf;stroke-width:2.2;marker-end:url(#sv-arrow)}.studyviz-map .studyviz-root-link{stroke:#4aa3df;stroke-width:2.8}.studyviz-svg-root rect{fill:#4aa3df;stroke:#2a6f97;stroke-width:2}.studyviz-svg-root text{fill:#fff;font-size:20px;font-weight:800}.studyviz-svg-node rect{fill:#fff;stroke:#9ec9dc;stroke-width:1.7}.studyviz-svg-node text{fill:#24556d;font-size:15px;font-weight:700}.studyviz-svg-node .studyviz-svg-desc{fill:#607d8b;font-size:11px;font-weight:500}.studyviz-map .studyviz-link{marker-end:none}.studyviz-map-wrap + .studyviz-grid{margin-top:12px}.studyviz-card{margin:15px 0;border:1px solid #d8e7f0;border-radius:14px;background:#fff;box-shadow:0 4px 14px rgba(60,100,130,.12);overflow:hidden}.studyviz-head{padding:12px 15px;background:#f4f9fc;color:#2a6f97;font-weight:700}.studyviz-body{padding:14px}.studyviz-node{display:inline-block;padding:9px 12px;border:1px solid #b9ddec;border-radius:10px;background:#fff;margin:5px;font-weight:600}.studyviz-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(180px,1fr));gap:10px}.studyviz-item{padding:10px;border:1px solid #e1e9ee;border-radius:10px;background:#fbfdff}.studyviz-arrow{text-align:center;color:#607d8b;font-size:1.2rem;padding:4px}.studyviz-table{width:100%;border-collapse:collapse}.studyviz-table th,.studyviz-table td{border:1px solid #dfe7ec;padding:8px;text-align:left}.studyviz-table th{background:#f4f9fc}.studyviz-chip{display:inline-block;padding:5px 8px;margin:3px;border-radius:999px;background:#eef7fb}.studyviz-actions{margin-top:10px;display:flex;gap:7px;flex-wrap:wrap}.studyviz-actions button,.studyviz-editor button{border:0;border-radius:8px;padding:8px 11px;background:#4aa3df;color:#fff;cursor:pointer;font-weight:600}.studyviz-answer{display:none;margin-top:8px;padding:9px;background:#f4f9fc;border-radius:8px}.studyviz-editor{margin:0 14px 14px;padding:9px;background:#f8fbff;border:1px solid #d8e7f0;border-radius:10px}.studyviz-editor summary{cursor:pointer;font-weight:700;color:#2a6f97}.studyviz-editor textarea{width:100%;min-height:120px;margin-top:8px;padding:9px;border:1px solid #b9ddec;border-radius:8px;font-family:monospace;font-size:.82rem}.studyviz-editor button{margin-top:7px}.studyviz-timeline{border-left:3px solid #4aa3df;margin:8px 15px;padding-left:15px}.studyviz-time{margin:0 0 12px;padding:9px;border:1px solid #d8e7f0;border-radius:10px;background:#fff}.studyviz-time b{color:#2a6f97}.studyviz-center{text-align:center}.studyviz-meter{height:12px;background:#e9eef2;border-radius:999px;overflow:hidden}.studyviz-meter>span{display:block;height:100%;background:#4aa3df}@media(max-width:768px){.studyviz-grid{grid-template-columns:1fr}}


        .plotly-placeholder { background: #f8fbff; padding: 20px; text-align: center; color: #2a6f97; border-radius: 10px; margin: 10px 0; }
        .typing-indicator { display:inline-flex; align-items:center; gap:4px; min-height:20px; }
        .typing-indicator span { width:6px; height:6px; border-radius:50%; background:#4aa3df; animation:escribir 1.2s infinite ease-in-out; }
        .typing-indicator span:nth-child(2){animation-delay:.15s}.typing-indicator span:nth-child(3){animation-delay:.30s}.typing-indicator span:nth-child(4){animation-delay:.45s}
        @keyframes escribir{0%,60%,100%{transform:translateY(0);opacity:.35}30%{transform:translateY(-5px);opacity:1}}
        .md-heading { color:#2a6f97; font-weight:700; font-size:1.05rem; margin:14px 0 7px; }
        .plot-editor { background:#f8fbff; border:1px solid #dff5ff; border-radius:10px; padding:10px; margin-top:8px; }
        .plot-editor summary { cursor:pointer; color:#2a6f97; font-weight:700; }
        .plot-editor-grid { display:grid; grid-template-columns:2fr 1fr 1fr auto; gap:7px; margin-top:9px; }
        .plot-editor input { min-width:0; padding:8px 10px; border:1px solid #c9dff0; border-radius:8px; outline:none; }
        .plot-editor button { border:0; border-radius:8px; padding:8px 12px; background:#4aa3df; color:#fff; cursor:pointer; font-weight:700; }
        @media(max-width:768px){.plot-editor-grid{grid-template-columns:1fr 1fr}}
        .studyviz-card{margin:15px 0;border:1px solid #c3e6cb;border-radius:14px;background:#fff;box-shadow:0 4px 14px rgba(60,100,130,.12);overflow:hidden}.studyviz-head{padding:12px 15px;background:#f1f8e9;color:#1b5e20;font-weight:700}.studyviz-body{padding:14px}.studyviz-node{display:inline-block;padding:9px 12px;border:1px solid #b8d8bf;border-radius:10px;background:#fff;margin:5px;font-weight:600}.studyviz-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(180px,1fr));gap:10px}.studyviz-item{padding:10px;border:1px solid #e1e9ee;border-radius:10px;background:#fbfdff}.studyviz-arrow{text-align:center;color:#607d8b;font-size:1.2rem;padding:4px}.studyviz-table{width:100%;border-collapse:collapse}.studyviz-table th,.studyviz-table td{border:1px solid #dfe7ec;padding:8px;text-align:left}.studyviz-table th{background:#f1f8e9}.studyviz-chip{display:inline-block;padding:5px 8px;margin:3px;border-radius:999px;background:#e8f5e9}.studyviz-actions{margin-top:10px;display:flex;gap:7px;flex-wrap:wrap}.studyviz-actions button,.studyviz-editor button{border:0;border-radius:8px;padding:8px 11px;background:#28a745;color:#fff;cursor:pointer;font-weight:600}.studyviz-answer{display:none;margin-top:8px;padding:9px;background:#f1f8e9;border-radius:8px}.studyviz-editor{margin:0 14px 14px;padding:9px;background:#f8fbff;border:1px solid #c3e6cb;border-radius:10px}.studyviz-editor summary{cursor:pointer;font-weight:700;color:#1b5e20}.studyviz-editor textarea{width:100%;min-height:120px;margin-top:8px;padding:9px;border:1px solid #b8d8bf;border-radius:8px;font-family:monospace;font-size:.82rem}.studyviz-editor button{margin-top:7px}.studyviz-timeline{border-left:3px solid #28a745;margin:8px 15px;padding-left:15px}.studyviz-time{margin:0 0 12px;padding:9px;border:1px solid #c3e6cb;border-radius:10px;background:#fff}.studyviz-time b{color:#1b5e20}.studyviz-center{text-align:center}.studyviz-meter{height:12px;background:#e9eef2;border-radius:999px;overflow:hidden}.studyviz-meter>span{display:block;height:100%;background:#28a745}@media(max-width:768px){.studyviz-grid{grid-template-columns:1fr}}


        * { box-sizing: border-box; margin: 0; padding: 0; }
        body { font-family: 'Segoe UI', Arial, sans-serif; background-color: #f0f7ff; display: flex; height: 100dvh; overflow: hidden; }
        #loading-screen { position: fixed; top: 0; left: 0; width: 100%; height: 100dvh; background-color: #0f0f1a; background-image: url('/static/carga.png'); background-size: cover; background-position: center; display: flex; flex-direction: column; align-items: center; justify-content: center; z-index: 9999; transition: opacity 0.8s ease; }
        @media (orientation: landscape) { #loading-screen { background-image: url('/static/carga_pc.png'); } }
        #loading-screen.hidden { opacity: 0; pointer-events: none; }
        .petalos-container { position: absolute; top: 0; left: 0; width: 100%; height: 100%; overflow: hidden; pointer-events: none; z-index: 1; }
        .petalo { position: absolute; top: -10%; width: 15px; height: 15px; background-color: #ffb7c5; border-radius: 15px 0 15px 0; opacity: 0.8; animation: caer linear infinite; }
        .petalo:nth-child(1) { left: 10%; animation-duration: 8s; animation-delay: 0s; width: 12px; height: 12px; }
        .petalo:nth-child(2) { left: 25%; animation-duration: 10s; animation-delay: 2s; width: 18px; height: 18px; background-color: #ff9eb5; }
        .petalo:nth-child(3) { left: 40%; animation-duration: 7s; animation-delay: 4s; width: 10px; height: 10px; }
        .petalo:nth-child(4) { left: 55%; animation-duration: 12s; animation-delay: 1s; width: 16px; height: 16px; }
        .petalo:nth-child(5) { left: 70%; animation-duration: 9s; animation-delay: 5s; width: 14px; height: 14px; background-color: #ffcad4; }
        .petalo:nth-child(6) { left: 85%; animation-duration: 11s; animation-delay: 3s; width: 20px; height: 20px; }
        .petalo:nth-child(7) { left: 50%; animation-duration: 6s; animation-delay: 6s; width: 8px; height: 8px; }
        .petalo:nth-child(8) { left: 95%; animation-duration: 13s; animation-delay: 2s; width: 15px; height: 15px; }
        @keyframes caer { 0% { transform: translateY(0) rotate(0deg) translateX(0); opacity: 0; } 10% { opacity: 0.9; } 50% { transform: translateY(50vh) rotate(180deg) translateX(20px); } 90% { opacity: 0.9; } 100% { transform: translateY(110vh) rotate(360deg) translateX(-20px); opacity: 0; } }
        .barra-carga-container { position: absolute; bottom: 4%; width: 60%; max-width: 400px; height: 15px; background-color: rgba(255, 255, 255, 0.1); border-radius: 20px; border: 2px solid #4aa3df; overflow: hidden; box-shadow: 0 0 15px #4aa3df; z-index: 2; }
        .barra-carga { width: 0%; height: 100%; background: linear-gradient(90deg, #00d2ff, #fff, #00d2ff); background-size: 200% 100%; border-radius: 20px; transition: width 0.1s linear; }
        .texto-porcentaje { position: absolute; bottom: 8%; color: white; font-weight: bold; font-size: 1.2rem; text-shadow: 0 0 5px #000, 0 0 10px #4aa3df; z-index: 3; }
        @media (orientation: landscape) { .barra-carga-container { bottom: 2%; } .texto-porcentaje { bottom: 6%; } }
        .sidebar { width: 320px; background: linear-gradient(180deg, #dff5ff 0%, #b3e0ff 100%); display: flex; flex-direction: column; padding: 15px; border-right: 2px solid #b3d9ff; flex-shrink: 0; overflow: hidden; transition: transform 0.3s ease; }
        .profile-header { display: flex; flex-direction: column; align-items: center; padding-bottom: 15px; border-bottom: 1px solid #a0d0ff; margin-bottom: 15px; flex-shrink: 0; }
        .profile-header img { width: 180px; height: 180px; object-fit: cover; border-radius: 25px; box-shadow: 0 10px 25px rgba(0,0,0,0.2); border: 4px solid #fff; }
        .profile-header h2 { margin-top: 12px; color: #2a6f97; font-size: 1.4rem; text-align: center; }
        .history-section { flex: 1; display: flex; flex-direction: column; overflow: hidden; }
        .history-title { font-size: 0.9rem; font-weight: bold; color: #2a6f97; margin-bottom: 10px; }
        .new-chat-btn { background: #4aa3df; color: white; border: none; padding: 10px 12px; border-radius: 8px; cursor: pointer; font-size: 0.85rem; width: 100%; margin-bottom: 10px; font-weight: bold; transition: 0.3s; }
        .new-chat-btn:hover { background: #2a6f97; }
        #historyList { overflow-y: auto; flex: 1; padding-right: 5px; }
        .chat-history-item { display: flex; justify-content: space-between; align-items: center; padding: 10px; border-radius: 8px; margin-bottom: 5px; cursor: pointer; font-size: 0.85rem; color: #333; background: #fff; border: 1px solid #dff5ff; transition: 0.2s; }
        .chat-history-item:hover { background: #e0f0ff; color: #2a6f97; border-color: #4aa3df; }
        .chat-history-item span { white-space: nowrap; overflow: hidden; text-overflow: ellipsis; flex: 1; }
        .delete-btn { display: none; background: transparent; border: none; color: #ff4d4d; cursor: pointer; font-size: 1rem; padding: 0 5px; transition: 0.2s; }
        .chat-history-item:hover .delete-btn { display: block; }
        .delete-btn:hover { color: #cc0000; transform: scale(1.2); }
        #historyList::-webkit-scrollbar { width: 5px; }
        #historyList::-webkit-scrollbar-thumb { background: #a0d0ff; border-radius: 5px; }
        .main-chat { flex: 1; display: flex; flex-direction: column; background: #ffffff; position: relative; }
        .chat-header { padding: 20px; border-bottom: 1px solid #eee; color: #2a6f97; font-weight: bold; font-size: 1.2rem; display: flex; align-items: center; justify-content: space-between; }
        .menu-btn { display: none; background: transparent; border: none; font-size: 1.8rem; color: #2a6f97; cursor: pointer; padding: 0 10px; }
        .switch-btn { background: #e0f0ff; color: #2a6f97; border: 1px solid #4aa3df; padding: 8px 12px; border-radius: 20px; cursor: pointer; font-weight: bold; font-size: 0.85rem; }
        .switch-btn:hover { background: #4aa3df; color: white; }
        .user-info { font-size: 0.9rem; color: #666; }
        #chat { flex: 1; overflow-y: auto; padding: 20px; display: flex; flex-direction: column; gap: 15px; }
        .mensaje { max-width: 85%; padding: 12px 16px; border-radius: 15px; line-height: 1.5; font-size: 0.95rem; white-space: pre-wrap; }
        .mensaje-usuario { align-self: flex-end; background: #4aa3df; color: white; border-bottom-right-radius: 2px; }
        .mensaje-miku { align-self: flex-start; background: #f0f7ff; color: #1b3a4b; border-bottom-left-radius: 2px; border: 1px solid #dff5ff; }
        .mensaje-miku b { color: #2a6f97; }
        .tarjeta-imagen { background: #fff; border-radius: 8px; padding: 10px; margin: 15px 0; border: 1px solid #e0e0e0; box-shadow: 0 2px 5px rgba(0,0,0,0.05); }
        .titulo-imagen { font-weight: bold; color: #2a6f97; font-size: 0.9rem; margin-bottom: 8px; text-transform: capitalize; }
        .tarjeta-imagen img { display: block; width: 100%; height: auto; max-height: 450px; object-fit: contain; background-color: #f8f9fa; border-radius: 5px; margin: 0 auto; border: 1px solid #eee; }
        .atribucion { font-size: 0.75rem; color: #666; margin-top: 8px; font-style: italic; border-top: 1px solid #eee; padding-top: 5px; }
        .input-area { padding: 15px; padding-bottom: 25px; border-top: 1px solid #eee; display: flex; gap: 10px; background: #fafafa; align-items: center; flex-wrap: wrap; }
        input[type="text"] { flex: 1; padding: 15px; border-radius: 30px; border: 1px solid #ddd; outline: none; font-size: 1rem; min-width: 160px; }
        input[type="text"]:focus { border-color: #4aa3df; box-shadow: 0 0 0 3px rgba(74, 163, 223, 0.2); }
        button.send-btn { padding: 15px 30px; background: #4aa3df; color: white; border: none; border-radius: 30px; cursor: pointer; font-weight: bold; transition: 0.3s; }
        button.send-btn:hover { background: #2a6f97; }
        .file-btn { background: #e0f0ff; border: 2px dashed #4aa3df; color: #2a6f97; padding: 12px 14px; border-radius: 30px; cursor: pointer; font-weight: bold; font-size: 0.85rem; white-space: nowrap; }
        .file-btn:hover { background: #d0e8ff; }
        .camera-btn { display: none; background: #fff0f5; border: 2px dashed #ff69b4; color: #d63384; padding: 12px 14px; border-radius: 30px; cursor: pointer; font-weight: bold; font-size: 0.85rem; white-space: nowrap; }
        .camera-btn:hover { background: #ffe4ec; }
        .archivos-seleccionados { width: 100%; display: flex; flex-wrap: wrap; gap: 8px; margin-top: 6px; }
        .archivo-chip { background: #e0f0ff; color: #2a6f97; padding: 5px 10px; border-radius: 20px; font-size: 0.8rem; display: flex; align-items: center; gap: 6px; }
        .archivo-chip button { background: none; border: none; color: #c62828; cursor: pointer; font-size: 1rem; line-height: 1; }
        .preview-imagen { max-width: 240px; max-height: 160px; border-radius: 10px; margin-top: 8px; border: 1px solid #b3d9ff; }
        .overlay { display: none; position: fixed; top: 0; left: 0; width: 100%; height: 100%; background: rgba(0,0,0,0.5); z-index: 998; }
        .modal-selector { display: none; position: fixed; top: 50%; left: 50%; transform: translate(-50%, -50%); background: white; padding: 20px; border-radius: 15px; box-shadow: 0 10px 30px rgba(0,0,0,0.3); z-index: 1000; width: 90%; max-width: 500px; text-align: center; }
        .modal-selector h3 { color: #2a6f97; margin-bottom: 15px; }
        .sisters-grid { display: grid; grid-template-columns: repeat(3, 1fr); gap: 10px; }
        .sister-card { cursor: pointer; padding: 10px; border-radius: 10px; border: 2px solid transparent; transition: 0.2s; background: #f0f7ff; }
        .sister-card:hover { border-color: #4aa3df; transform: scale(1.05); }
        .sister-card img { width: 100%; height: 100px; object-fit: cover; border-radius: 10px; }
        .sister-card p { font-size: 0.8rem; font-weight: bold; color: #2a6f97; margin-top: 5px; }
        .logout-btn { background: #fff0f5; color: #d63384; border: 1px solid #ffb6c1; padding: 6px 10px; border-radius: 15px; cursor: pointer; font-size: 0.8rem; font-weight: bold; }
        .logout-btn:hover { background: #ffb6c1; color: white; }
        @media (max-width: 768px) {
            .sidebar { position: fixed; top: 0; left: 0; height: 100dvh; z-index: 999; transform: translateX(-100%); }
            .sidebar.active { transform: translateX(0); }
            .overlay.active { display: block; }
            .menu-btn { display: block; }
            .chat-header { padding: 15px; font-size: 1.1rem; flex-wrap: wrap; gap: 5px; }
            .sisters-grid { grid-template-columns: repeat(2, 1fr); }
            .barra-carga-container { width: 80%; bottom: 8%; }
            .texto-porcentaje { bottom: 12%; }
        }
        .studyviz-card, .mathviz-card { white-space: normal; }
        .md-p { margin: 8px 0; }
        .md-heading { font-weight: bold; font-size: 1.08rem; margin: 16px 0 6px; }
        .md-item { display: flex; gap: 8px; margin: 4px 0 4px 8px; }
        .md-linea { border: 0; border-top: 1px solid #c9dff0; margin: 14px 0; }
        .md-tabla { overflow-x: auto; margin: 10px 0; }
        .md-tabla table { border-collapse: collapse; width: 100%; background: #fff; font-size: 0.92rem; }
        .md-tabla th, .md-tabla td { border: 1px solid #c9dff0; padding: 8px 10px; text-align: left; vertical-align: top; }
        .md-tabla th { background: #e0f0ff; color: #2a6f97; }
        .mapa-titulo { font-weight: bold; color: #2a6f97; margin: 16px 0 8px; }
        .mapa-fila { display: flex; gap: 10px; align-items: flex-start; margin-bottom: 7px; padding: 7px 9px; text-align: left; border-radius: 10px; cursor: pointer; }
        .mapa-fila > span { flex: 0 0 30px; height: 30px; border-radius: 9px; border: 2px solid; font-weight: bold; display: flex; align-items: center; justify-content: center; font-size: 0.85rem; }
        .mapa-fila small { display: block; color: #667; font-size: 0.72rem; font-weight: bold; }
        .mapa-fila.nivel-0, .mapa-fila.nivel-1 { background: #fff; border-left: 5px solid; box-shadow: 0 1px 5px rgba(0,0,0,0.07); }
        .mapa-fila.nivel-2 { margin-left: 24px; }
        .mapa-fila.nivel-3 { margin-left: 48px; }
        .mapa-fila.activo { background: #fff3bf; }
        .mapa-opciones { display: flex; flex-wrap: wrap; align-items: center; gap: 6px; margin-bottom: 9px; font-size: 0.85rem; }
        .mapa-opciones button { border: 1px solid #a9cfe8; background: #fff; color: #2a6f97; border-radius: 20px; padding: 6px 12px; cursor: pointer; font-size: 0.82rem; }
        .mapa-opciones button.elegido { background: #2a6f97; border-color: #2a6f97; color: #fff; font-weight: bold; }
        .mapa-opciones button.mapa-boton { background: #e0f0ff; border-color: #4aa3df; font-weight: bold; }
        .mapa-lienzo { overflow: auto; border-radius: 14px; padding: 10px; border: 1px solid #d8e7f0; }
        .mapa-lienzo svg { display: block; margin: auto; width: 100%; max-height: 70vh; height: auto; }
        .mapa-nodo { cursor: pointer; }
        .mapa-nodo.activo { filter: drop-shadow(0 0 7px #ffb300) drop-shadow(0 0 3px #ffb300); }
        .pres { white-space: normal; background: #fff; border: 2px solid #cfe7f7; border-radius: 14px; padding: 14px; margin-top: 8px; max-width: 100%; }
        .pres-titulo { font-weight: bold; color: #2a6f97; font-size: 1.05rem; margin-bottom: 8px; }
        .pres-reloj { display: flex; align-items: baseline; gap: 10px; flex-wrap: wrap; margin-bottom: 6px; }
        .pres-tiempo { font-size: 2rem; font-weight: bold; color: #2a6f97; font-variant-numeric: tabular-nums; }
        .pres-nota { color: #b26a00; }
        .pres-barra { height: 10px; background: #e6f2fb; border-radius: 6px; overflow: hidden; margin-bottom: 10px; }
        .pres-barra i { display: block; height: 100%; width: 4%; background: linear-gradient(90deg, #4aa3df, #7bc4f0); transition: width 1s linear; }
        .pres-paso { padding: 3px 0; color: #888; font-size: 0.9rem; }
        .pres-paso.activo { color: #2a6f97; font-weight: bold; }
        .pres-paso.hecho { color: #2e8b57; }
        .pres-paso.hecho span { font-weight: 900; }
        .pres-pasos { display: flex; flex-direction: column; gap: 3px; }
        .pres-paso.activo { background: #eef7fd; border-radius: 7px; padding: 5px 7px; }
        .pres-msg { margin-top: 6px; color: #666; font-size: 0.85rem; }
        .pres-resumen { margin-bottom: 8px; line-height: 1.5; }
        .pres-detalle { margin-bottom: 10px; font-size: 0.88rem; }
        .pres-detalle summary { cursor: pointer; color: #2a6f97; }
        .pres-lista { display: flex; flex-direction: column; gap: 2px; margin-top: 6px; }
        .pres-ayuda { background: #eef7fd; border-radius: 10px; padding: 8px 10px; font-size: 0.86rem; color: #355; margin: 8px 0; line-height: 1.45; }
        .pres-slots { display: flex; flex-direction: column; gap: 8px; margin-bottom: 8px; }
        .pres-slot { display: flex; align-items: center; gap: 10px; background: #f6fbff; border: 1px solid #dff0fb; border-radius: 12px; padding: 8px; }
        .pres-slot.lleno { background: #effaf2; border-color: #b9e3c6; }
        .pres-num { width: 30px; height: 30px; flex: none; border-radius: 50%; background: #4aa3df; color: #fff; font-weight: bold; display: flex; align-items: center; justify-content: center; }
        .pres-info { flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 2px; }
        .pres-info b { overflow-wrap: anywhere; }
        .pres-info small { color: #666; }
        .pres-buscar { font-size: 0.82rem; color: #2a6f97; }
        .pres-miniatura img { width: 52px; height: 52px; object-fit: cover; border-radius: 8px; display: block; }
        .pres-boton { background: #4aa3df; color: #fff; padding: 8px 14px; border-radius: 10px; cursor: pointer; font-weight: bold; font-size: 0.88rem; flex: none; display: inline-block; }
        .pres-boton.grande { padding: 10px 16px; }
        .pres-contador { margin-top: 6px; font-size: 0.85rem; color: #555; }
        .pres-fila { margin: 10px 0 4px; }
        .pres-estilo { padding: 6px 8px; border-radius: 8px; border: 1px solid #bcd; font-family: inherit; }
        .pres-acciones { display: flex; gap: 8px; flex-wrap: wrap; margin-top: 10px; }
        .pres-acciones button { border: none; border-radius: 10px; padding: 10px 16px; font-weight: bold; cursor: pointer; font-family: inherit; background: #2a6f97; color: #fff; }
        .pres-acciones .pres-sin { background: #e3eef7; color: #2a6f97; }
        .pres-acciones button:disabled { opacity: 0.6; cursor: wait; }
        .pres-error { color: #b3261e; background: #fdecea; border-radius: 10px; padding: 8px 10px; margin-top: 8px; font-size: 0.9rem; }
        .pres-descarga { display: inline-block; background: #2e8b57; color: #fff !important; text-decoration: none; padding: 12px 18px; border-radius: 12px; font-weight: bold; margin: 6px 0; }
        .main-chat, .mensaje { min-width: 0; }
        .mensaje .md-h1 { font-size: 1.25rem; }
        .mensaje .md-h3 { font-size: 0.95rem; margin-left: 10px; }
        .num-concepto { display: inline-flex; align-items: center; justify-content: center; min-width: 30px; height: 30px; padding: 0 4px; margin-right: 6px; border: 2px solid #2a6f97; border-radius: 9px; background: #fff; color: #2a6f97; font-size: 0.85rem; font-weight: bold; cursor: pointer; vertical-align: middle; }
        .num-concepto.activo { box-shadow: 0 0 0 4px #ffb300; }
        .chat-history-item.actual { background: #fff; border: 2px solid #2a6f97; font-weight: bold; }
    </style>
</head>
<body>
    <div id="loading-screen">
        <div class="petalos-container">
            <div class="petalo"></div><div class="petalo"></div><div class="petalo"></div>
            <div class="petalo"></div><div class="petalo"></div><div class="petalo"></div>
            <div class="petalo"></div><div class="petalo"></div>
        </div>
        <div class="texto-porcentaje" id="texto-porcentaje">0%</div>
        <div class="barra-carga-container">
            <div class="barra-carga" id="mi-barra"></div>
        </div>
    </div>

    <!-- Progreso independiente: no depende del JavaScript del chat -->
    <script>
    (() => {
        const barraCarga = document.getElementById('mi-barra');
        const textoCarga = document.getElementById('texto-porcentaje');
        const pantallaCarga = document.getElementById('loading-screen');

        if (!pantallaCarga) return;

        let porcentajeCarga = 0;
        let cargaCerrada = false;

        const terminarCarga = () => {
            if (cargaCerrada) return;
            cargaCerrada = true;
            porcentajeCarga = 100;

            if (barraCarga) barraCarga.style.width = '100%';
            if (textoCarga) textoCarga.textContent = '100%';

            if (temporizadorCarga) window.clearInterval(temporizadorCarga);

            window.setTimeout(() => {
                pantallaCarga.classList.add('hidden');
            }, 350);
        };

        const temporizadorCarga = window.setInterval(() => {
            porcentajeCarga = Math.min(100, porcentajeCarga + 2);

            if (barraCarga) barraCarga.style.width = porcentajeCarga + '%';
            if (textoCarga) textoCarga.textContent = porcentajeCarga + '%';

            if (porcentajeCarga >= 100) terminarCarga();
        }, 100);

        // Respaldo si el navegador ralentiza los intervalos.
        window.setTimeout(terminarCarga, 8000);
    })();
    </script>

    <div class="overlay" id="overlay" onclick="toggleMenu()"></div>
    <div class="overlay" id="overlay-modal" onclick="cerrarModal()" style="z-index: 999;"></div>

    <div class="modal-selector" id="modal-selector">
        <h3>Elige a tu hermana favorita</h3>
        <div class="sisters-grid">
            <div class="sister-card" onclick="cambiarHermana('Ichika', 'ichika.jpg')"><img src="/static/ichika.jpg" alt="Ichika"><p>Ichika</p></div>
            <div class="sister-card" onclick="cambiarHermana('Nino', 'nino.jpg')"><img src="/static/nino.jpg" alt="Nino"><p>Nino</p></div>
            <div class="sister-card" onclick="cambiarHermana('Miku', 'miku.webp')"><img src="/static/miku.webp" alt="Miku"><p>Miku</p></div>
            <div class="sister-card" onclick="cambiarHermana('Yotsuba', 'yotsuba.jpg')"><img src="/static/yotsuba.jpg" alt="Yotsuba"><p>Yotsuba</p></div>
            <div class="sister-card" onclick="cambiarHermana('Itsuki', 'itsuki.jpg')"><img src="/static/itsuki.jpg" alt="Itsuki"><p>Itsuki</p></div>
        </div>
    </div>

    <div class="modal-selector" id="modal-tiempo" style="display: none; z-index: 1001;">
        <h3>⏳ Límite de chats alcanzado</h3>
        <p style="color: #555; font-size: 0.9rem; margin-bottom: 15px; line-height: 1.4;">Has llegado al límite de <b>12 chats</b> en este perfil.<br>Para crear uno nuevo se borrará el más antiguo (en el historial aparece con ⏳). Elige en cuánto tiempo.</p>
        <div style="display: flex; flex-direction: column; gap: 10px;">
            <button class="new-chat-btn" onclick="iniciarTemporizador(2)" style="background: #4aa3df;">2 Minutos</button>
            <button class="new-chat-btn" onclick="iniciarTemporizador(3)" style="background: #4aa3df;">3 Minutos</button>
            <button class="new-chat-btn" onclick="iniciarTemporizador(5)" style="background: #4aa3df;">5 Minutos</button>
            <button class="new-chat-btn" onclick="cerrarModalTiempo()" style="background: #ff4d4d; margin-top: 5px;">Cancelar</button>
        </div>
    </div>

    <div class="modal-selector" id="modal-reporte" style="display: none; z-index: 1002;">
        <h3>📝 Reportar un problema</h3>
        <p style="color: #555; font-size: 0.9rem; margin-bottom: 15px;">Cuéntanos qué error encontraste.</p>
        <textarea id="texto-reporte" rows="4" style="width: 100%; padding: 10px; border-radius: 8px; border: 1px solid #ccc; margin-bottom: 15px; font-family: inherit; resize: none;" placeholder="Describe el problema..."></textarea>
        <div style="display: flex; gap: 10px;">
            <button class="new-chat-btn" onclick="enviarReporte()" style="background: #4aa3df;">Enviar</button>
            <button class="new-chat-btn" onclick="cerrarModalReporte()" style="background: #ff4d4d;">Cancelar</button>
        </div>
    </div>

    <div class="sidebar" id="sidebar">
        <div class="profile-header">
            <img id="sidebar-img" src="/static/miku.webp" alt="Miku Nakano">
            <h2 id="sidebar-name">Miku Nakano AI 💙</h2>
        </div>
        <div class="history-section">
            <div class="history-title">Tus Chats</div>
            <button class="new-chat-btn" onclick="nuevoChat()">+ Nuevo Chat</button>
            <div id="historyList"></div>
        </div>
    </div>

    <div class="main-chat">
        <div class="chat-header">
            <div style="display: flex; align-items: center;">
                <button class="menu-btn" onclick="toggleMenu()">☰</button>
                <span style="margin-left: 10px;">💬 Conversación con <span id="header-name">Miku</span></span>
            </div>
            <div style="display: flex; align-items: center; gap: 10px; flex-wrap: wrap;">
                {% if is_admin %}
                <a href="/admin" style="text-decoration: none; font-size: 1.2rem; background: #e0f0ff; padding: 8px; border-radius: 50%; border: 1px solid #4aa3df; position: relative;" title="Panel de Administrador">
                    🛠️
                    {% if reportes_nuevos > 0 %}
                    <span style="position: absolute; top: -5px; right: -5px; background: red; color: white; border-radius: 50%; padding: 2px 6px; font-size: 0.7rem; font-weight: bold;">{{ reportes_nuevos }}</span>
                    {% endif %}
                </a>
                {% endif %}
                <button class="switch-btn" onclick="abrirModalReporte()" style="background: #fff0f5; border-color: #ffb6c1; color: #d63384;">⚠️ Reportar</button>
                <button class="switch-btn" onclick="abrirModal()">Cambiar Hermana</button>
                <span class="user-info">{{ user_name }}</span>
                <a href="/logout" class="logout-btn" title="Cerrar sesión / Cambiar cuenta">🚪 Cambiar cuenta</a>
            </div>
        </div>
        <div id="chat">
            <div class="mensaje mensaje-miku"><b>Miku:</b> ¡Hola! 💙 Me alegra mucho que estés aquí. ¿En qué te puedo ayudar hoy? Puedo ayudarte con matemáticas, física, química, inglés, historia o cualquier tema de colegio y universidad.</div>
        </div>
        <div class="input-area">
            <label class="file-btn">📎<input type="file" id="fileInput" multiple accept=".txt,.py,.js,.html,.css,.md,.json,.pdf,.png,.jpg,.jpeg,.webp,.gif" style="display:none;" onchange="mostrarArchivos()"></label>
            <label class="camera-btn" id="cameraBtn">📷 Tomar foto<input type="file" id="cameraInput" accept="image/*" capture="environment" style="display:none;" onchange="mostrarArchivosCamara()"></label>
            <input type="text" id="mensaje" placeholder="Escribe algo, un ejercicio o pega una captura (Ctrl+V)..." onkeypress="if(event.key === 'Enter') enviar()">
            <button class="send-btn" onclick="enviar()">Enviar</button>
            <div class="archivos-seleccionados" id="listaArchivos"></div>
        </div>
    </div>

    <script>
        const csrfToken = document.querySelector('meta[name="csrf-token"]').getAttribute('content');
        let archivosTemporales = [];

        // Detectar móvil/tablet para mostrar botón de cámara
        const esMovil = /Mobi|Android|iPhone|iPad|iPod|BlackBerry|IEMobile|Opera Mini/i.test(navigator.userAgent);
        if (esMovil) {
            document.getElementById('cameraBtn').style.display = 'inline-block';
        }

        function escapeHtml(s) { return String(s).replace(/[&<>"']/g, c => ({'&':'&amp;', '<':'&lt;', '>':'&gt;', '"':'&quot;', "'":'&#39;'}[c])); }
        function mostrarArchivos() { Array.from(document.getElementById('fileInput').files).forEach(f => archivosTemporales.push(f)); actualizarListaArchivos(); }
        function mostrarArchivosCamara() { Array.from(document.getElementById('cameraInput').files).forEach(f => archivosTemporales.push(f)); actualizarListaArchivos(); }
        function actualizarListaArchivos() { const lista = document.getElementById('listaArchivos'); lista.innerHTML = ''; archivosTemporales.forEach((file, index) => { const chip = document.createElement('div'); chip.className = 'archivo-chip'; chip.innerHTML = `${file.name || 'Captura.png'} <button onclick="quitarArchivo(${index})">×</button>`; lista.appendChild(chip); }); }
        function quitarArchivo(index) { archivosTemporales.splice(index, 1); actualizarListaArchivos(); }
        document.addEventListener('paste', function(e) { const items = (e.clipboardData || e.originalEvent.clipboardData).items; for (let item of items) { if (item.type.indexOf('image') !== -1) { e.preventDefault(); const blob = item.getAsFile(); const file = new File([blob], `captura_${Date.now()}.png`, { type: blob.type }); archivosTemporales.push(file); actualizarListaArchivos(); } } });

        let currentChatId = Date.now().toString();

        // Lectura segura del almacenamiento: un historial dañado no bloquea el chat.
        let currentSister = "Miku";
        let chats = {};
        try {
            currentSister = localStorage.getItem('miku_hermana') || "Miku";
            const historialGuardado = localStorage.getItem('miku_chats_' + currentSister);
            const historialParseado = historialGuardado ? JSON.parse(historialGuardado) : {};
            chats = historialParseado && typeof historialParseado === 'object' && !Array.isArray(historialParseado)
                ? historialParseado
                : {};
        } catch (error) {
            console.warn('No se pudo recuperar el historial local; se inicia vacío:', error);
            currentSister = "Miku";
            chats = {};
        }

        const saludos = {
            "Ichika": "¡Hola! 💙 Me alegra verte. Puedo ayudarte con matemáticas, física, lógica o cualquier tema de colegio y universidad. ¿En qué trabajamos hoy?",
            "Nino": "Hola... Qué bueno que estés aquí. Soy buena en inglés y también en matemáticas. Dime qué necesitas.",
            "Miku": "¡Hola! 💙 Me alegra mucho que estés aquí. Puedo ayudarte con historia, literatura, matemáticas, química o cualquier tema de estudios. Estoy para escucharte.",
            "Yotsuba": "¡Holaaa! 🌟 Qué alegría verte. ¿Necesitas ayuda con matemáticas, un plan de estudio o motivación? ¡Cuéntame!",
            "Itsuki": "Hola. Me alegra que estés aquí. Puedo ayudarte con ciencias, química, matemáticas o cualquier tema escolar y universitario. ¿Qué necesitas?"
        };

        function toggleMenu() { document.getElementById('sidebar').classList.toggle('active'); document.getElementById('overlay').classList.toggle('active'); }
        function abrirModal() { document.getElementById('modal-selector').style.display = 'block'; document.getElementById('overlay-modal').style.display = 'block'; }
        function cerrarModal() { document.getElementById('modal-selector').style.display = 'none'; document.getElementById('overlay-modal').style.display = 'none'; }
        function abrirModalReporte() { document.getElementById('modal-reporte').style.display = 'block'; document.getElementById('overlay-modal').style.display = 'block'; }
        function cerrarModalReporte() { document.getElementById('modal-reporte').style.display = 'none'; document.getElementById('overlay-modal').style.display = 'none'; }

        async function enviarReporte() {
            const texto = document.getElementById('texto-reporte').value.trim();
            if (!texto) return alert("Por favor escribe el problema.");
            try {
                const res = await fetch('/reportar', { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-CSRFToken': csrfToken }, body: JSON.stringify({ reporte: texto }) });
                if (res.ok) { alert("¡Gracias! Tu reporte fue enviado. 💙"); document.getElementById('texto-reporte').value = ''; cerrarModalReporte(); }
                else { alert("Hubo un error al enviar el reporte."); }
            } catch (e) { alert("Error de conexión."); }
        }

        function cambiarHermana(nombre, imagen) {
            localStorage.setItem('miku_chats_' + currentSister, JSON.stringify(chats));
            currentSister = nombre;
            localStorage.setItem('miku_hermana', nombre);
            chats = JSON.parse(localStorage.getItem('miku_chats_' + currentSister)) || {};
            document.getElementById('sidebar-name').innerText = nombre + " Nakano AI";
            document.getElementById('header-name').innerText = nombre;
            document.getElementById('sidebar-img').src = "/static/" + imagen;
            currentChatId = Date.now().toString();
            document.getElementById('chat').innerHTML = `<div class="mensaje mensaje-miku"><b>${nombre}:</b> ${saludos[nombre]}</div>`;
            renderizarHistorial();
            revisarBorrado();
            cerrarModal();
            if (window.MathJax?.typesetPromise) MathJax.typesetPromise();
        }

        function guardarChats() { localStorage.setItem('miku_chats_' + currentSister, JSON.stringify(chats)); renderizarHistorial(); }

        function renderizarHistorial() {
            const list = document.getElementById('historyList');
            list.innerHTML = '';
            Object.keys(chats).sort((a, b) => b - a).forEach(id => {
                const chat = chats[id];
                if (!chat || !chat.length) return;
                const div = document.createElement('div');
                div.className = 'chat-history-item' + (id === currentChatId ? ' actual' : '');
                div.title = 'Abrir y continuar este chat';
                const span = document.createElement('span');
                span.textContent = (id === leerBorrado()?.id ? '⏳ ' : '') + (chat[0].texto || 'Chat');
                const btn = document.createElement('button');
                btn.className = 'delete-btn';
                btn.textContent = '🗑️';
                // Toda la casilla abre el chat, no solo las letras.
                div.onclick = () => { cargarChat(id); cerrarMenu(); };
                btn.onclick = e => {
                    e.stopPropagation();
                    if (!confirm('¿Eliminar este chat?')) return;
                    delete chats[id];
                    guardarChats();
                    if (currentChatId === id) ejecutarNuevoChat();
                };
                div.append(span, btn);
                list.appendChild(div);
            });
        }

        // ----- Límite de chats por hermana -----
        const MAX_CHATS = 12;
        let temporizadorBorrado = null;
        const claveBorrado = () => 'miku_borrado_' + currentSister;
        function leerBorrado() {
            try { return JSON.parse(localStorage.getItem(claveBorrado())); } catch (e) { return null; }
        }
        function limiteAlcanzado() {
            const pendiente = leerBorrado()?.id;
            return Object.keys(chats).filter(id => id !== pendiente).length >= MAX_CHATS;
        }
        // El borrado programado se guarda, así se cumple aunque recargues o cambies de hermana.
        function revisarBorrado() {
            clearTimeout(temporizadorBorrado);
            const pendiente = leerBorrado();
            if (!pendiente) return;
            const falta = pendiente.hora - Date.now();
            if (falta > 0) { temporizadorBorrado = setTimeout(revisarBorrado, falta); return; }
            localStorage.removeItem(claveBorrado());
            delete chats[pendiente.id];
            guardarChats();
            if (currentChatId === pendiente.id) ejecutarNuevoChat();
        }
        function mostrarAvisoLimite() {
            document.getElementById('modal-tiempo').style.display = 'block';
            document.getElementById('overlay-modal').style.display = 'block';
        }
        function nuevoChat() {
            revisarBorrado();
            if (limiteAlcanzado()) return mostrarAvisoLimite();
            ejecutarNuevoChat();
        }
        function iniciarTemporizador(minutos) {
            cerrarModalTiempo();
            const anterior = leerBorrado();
            if (anterior) { delete chats[anterior.id]; localStorage.removeItem(claveBorrado()); guardarChats(); }
            const antiguo = Object.keys(chats).sort((a, b) => a - b)[0];
            localStorage.setItem(claveBorrado(), JSON.stringify({ id: antiguo, hora: Date.now() + minutos * 60000 }));
            renderizarHistorial();
            ejecutarNuevoChat();
            revisarBorrado();
        }

        function cerrarModalTiempo() {
            document.getElementById('modal-tiempo').style.display = 'none';
            document.getElementById('overlay-modal').style.display = 'none';
        }

        function cerrarMenu() {
            document.getElementById('sidebar').classList.remove('active');
            document.getElementById('overlay').classList.remove('active');
        }

        function ejecutarNuevoChat() {
            currentChatId = Date.now().toString();
            document.getElementById('chat').innerHTML = `<div class="mensaje mensaje-miku"><b>${currentSister}:</b> ${saludos[currentSister]}</div>`;
            cerrarMenu();
            renderizarHistorial();
        }

        function cargarChat(id) {
            const chat = chats[id];
            if (!Array.isArray(chat)) return;
            currentChatId = id;
            const chatDiv = document.getElementById('chat');
            chatDiv.innerHTML = '';
            chat.forEach(msg => {
                // Cada mensaje va por separado: uno dañado no impide abrir el resto.
                const caja = document.createElement('div');
                caja.className = 'mensaje ' + (msg.role === 'user' ? 'mensaje-usuario' : 'mensaje-miku');
                caja.innerHTML = msg.role === 'user' ? `<b>Tú:</b> ${escapeHtml(msg.texto)}` : `<b>${escapeHtml(msg.hermana || currentSister)}:</b> ${msg.html}`;
                chatDiv.appendChild(caja);
            });
            renderizarHistorial();
            dibujarRecursos(chatDiv).then(() => chatDiv.scrollTop = chatDiv.scrollHeight);
        }

        async function dibujarRecursos(contenedor) {
            try { await window.MathJax?.typesetPromise?.([contenedor]); } catch (e) { console.warn('MathJax:', e); }
            [renderizarPlotsPendientes, renderizarMathVizPendientes, renderizarStudyVizPendientes].forEach(dibujar => {
                try { dibujar(contenedor); } catch (e) { console.warn(e); }
            });
        }

        // Los últimos mensajes del chat abierto, para que la IA pueda continuarlo.
        function contextoDelChat(chat) {
            return JSON.stringify(chat.slice(-6).map(m => {
                let texto = m.texto || '';
                if (m.role !== 'user') {
                    const caja = document.createElement('template');
                    caja.innerHTML = m.html || '';
                    caja.content.querySelectorAll('.num-concepto, .tarjeta-imagen').forEach(x => x.remove());
                    texto = [...caja.content.childNodes].map(n => n.textContent).join('\n');
                }
                return { role: m.role === 'user' ? 'user' : 'assistant', content: texto.slice(0, 1200) };
            }).filter(m => m.content.trim()));
        }

        async function enviar() {
            const input = document.getElementById('mensaje');
            const chatDiv = document.getElementById('chat');
            const mensaje = input.value.trim();
            const files = [...archivosTemporales];
            const tieneArchivos = files.length > 0;
            if (!mensaje && !tieneArchivos) return;
            if (chats[currentChatId] && chats[currentChatId].length >= 700) {
                alert("Este chat ya tiene demasiados mensajes. Crea un Nuevo Chat. 💙");
                return;
            }
            if (!chats[currentChatId]) {
                if (limiteAlcanzado()) return mostrarAvisoLimite();
                chats[currentChatId] = [];
            }
            const contexto = contextoDelChat(chats[currentChatId]);
            let textoMostrar = mensaje || "(Archivos enviados)";
            if (tieneArchivos) {
                textoMostrar += "\n📎 " + files.map(f => f.name || "captura.png").join(", ");
            }
            chats[currentChatId].push({ role: 'user', texto: textoMostrar });
            let htmlUsuario = `<b>Tú:</b> ${escapeHtml(mensaje || "(Sin texto)")}`;
            if (tieneArchivos) {
                htmlUsuario += "<br><br>";
                files.forEach(file => {
                    if (file.type && file.type.startsWith('image/')) {
                        const url = URL.createObjectURL(file);
                        htmlUsuario += `<img src="${url}" class="preview-imagen" alt="imagen"><br>`;
                    } else {
                        htmlUsuario += `📎 ${escapeHtml(file.name || 'archivo')}<br>`;
                    }
                });
            }
            chatDiv.insertAdjacentHTML('beforeend', `<div class="mensaje mensaje-usuario">${htmlUsuario}</div>`);
            input.value = '';
            archivosTemporales = [];
            document.getElementById('fileInput').value = '';
            document.getElementById('cameraInput').value = '';
            document.getElementById('listaArchivos').innerHTML = '';
            chatDiv.scrollTop = chatDiv.scrollHeight;
            const idPensando = 'pensando-' + Date.now();
            chatDiv.insertAdjacentHTML('beforeend', `<div class="mensaje mensaje-miku" id="${idPensando}"><b>${escapeHtml(currentSister)}:</b> <span class="typing-indicator" aria-label="Escribiendo"><span></span><span></span><span></span><span></span></span></div>`);
            chatDiv.scrollTop = chatDiv.scrollHeight;
            guardarChats();
            const envio = { id: currentChatId, chats: chats, hermana: currentSister };
            if (esPedidoPresentacion(mensaje) && !tieneArchivos) { await presentacion(mensaje, idPensando, envio); return; }
            try {
                const formData = new FormData();
                formData.append('mensaje', mensaje);
                formData.append('hermana', currentSister);
                formData.append('historial', contexto);
                files.forEach(file => formData.append('archivos', file));
                const response = await fetch('/responder', { method: 'POST', headers: { 'X-CSRFToken': csrfToken }, body: formData });
                const contentType = response.headers.get('content-type') || '';
                if (!contentType.includes('application/json')) {
                    const textoError = await response.text();
                    throw new Error(`El servidor respondió con HTTP ${response.status}. ${textoError.slice(0, 180)}`);
                }
                const data = await response.json();
                if (!response.ok) throw new Error(data.respuesta || data.error || `Error del servidor (${response.status}).`);
                if (!data || typeof data.respuesta !== 'string') throw new Error('El servidor no devolvió una respuesta válida.');
                const htmlRespuesta = procesarRespuestaConGraficos(data.respuesta);
                const guardados = envio.hermana === currentSister ? chats : JSON.parse(localStorage.getItem('miku_chats_' + envio.hermana)) || {};
                if (!guardados[envio.id]) return;  // el chat se borró mientras llegaba la respuesta
                guardados[envio.id].push({ role: 'miku', html: htmlRespuesta, hermana: envio.hermana });
                localStorage.setItem('miku_chats_' + envio.hermana, JSON.stringify(guardados));
                if (envio.hermana === currentSister) renderizarHistorial();
                const destino = document.getElementById(idPensando);
                if (!destino) {
                    // Si saliste y volviste a este chat mientras respondía, se vuelve a mostrar.
                    if (envio.hermana === currentSister && envio.id === currentChatId) cargarChat(envio.id);
                    return;
                }
                await escribirRespuestaProgresiva(destino, htmlRespuesta, envio.hermana);
                await dibujarRecursos(destino);
            } catch (e) {
                const destino = document.getElementById(idPensando);
                if (destino) destino.innerHTML = `<b>${escapeHtml(currentSister)}:</b> No pude completar la respuesta. ${escapeHtml(e && e.message ? e.message : 'Revisa la conexión e inténtalo de nuevo.')} 💙`;
                console.error('Error /responder:', e);
            }
        }

        // ========== RESPUESTAS ANIMADAS + MARKDOWN + GRÁFICAS ==========
        function limpiarMarkdownVisual(texto) {
            const formulas = [];
            texto = texto.replace(/\$\$[\s\S]+?\$\$|\\\[[\s\S]+?\\\]|\\\([\s\S]+?\\\)|\$[^$\n]+\$/g, f => `@@F${formulas.push(f) - 1}@@`);
            const estilo = t => t.replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>')
                .replace(/(?<!\*)\*([^*\n]+)\*(?!\*)/g, '<em>$1</em>').replace(/`([^`\n]+)`/g, '<code>$1</code>');
            const esRegla = t => /^\s*([-*_])(\s*\1){2,}\s*$/.test(t);
            const esSeparador = t => t.includes('|') && /^[\s|:-]+$/.test(t) && t.includes('-');
            const celdas = t => t.trim().replace(/^\||\|$/g, '').split('|').map(c => estilo(c.trim()));
            const lineas = texto.split('\n'), salida = [];
            for (let i = 0; i < lineas.length; i++) {
                const l = lineas[i].trim();
                if (!l) continue;
                if (l.startsWith('|') || (l.includes('|') && esSeparador(lineas[i + 1] || ''))) {
                    const filas = [];
                    while (i < lineas.length && lineas[i].includes('|')) { if (!esSeparador(lineas[i])) filas.push(celdas(lineas[i])); i++; }
                    i--;
                    if (!filas.length) continue;
                    const fila = (f, etiqueta) => '<tr>' + f.map(c => `<${etiqueta}>${c}</${etiqueta}>`).join('') + '</tr>';
                    salida.push(`<div class="md-tabla"><table><thead>${fila(filas[0], 'th')}</thead><tbody>${filas.slice(1).map(f => fila(f, 'td')).join('')}</tbody></table></div>`);
                    continue;
                }
                let m;
                if (esRegla(l)) salida.push('<hr class="md-linea">');
                else if ((m = l.match(/^#{1,6}\s+(.+)$/))) salida.push(`<div class="md-heading md-h${l.indexOf(' ')}">${estilo(m[1].replace(/\*\*/g, ''))}</div>`);
                else if (l.startsWith('<') || l.startsWith('@@@')) salida.push(l);
                else if ((m = l.match(/^(?:[-*•]\s+|(\d+[.)])\s+)(.+)$/))) salida.push(`<div class="md-item"><span>${m[1] || '•'}</span><div>${estilo(m[2])}</div></div>`);
                else salida.push(`<div class="md-p">${estilo(l.replace(/^>\s*/, ''))}</div>`);
            }
            return salida.join('').replace(/@@F(\d+)@@/g, (m, n) => formulas[n].replace(/</g, '&lt;'));
        }
        function evaluarFormulaGrafica(formula,x) {
            let f=String(formula).trim().replace(/\^/g,'**').replace(/\bpi\b/gi,'Math.PI').replace(/\bsqrt\s*\(/gi,'Math.sqrt(').replace(/\bsin\s*\(/gi,'Math.sin(').replace(/\bcos\s*\(/gi,'Math.cos(').replace(/\btan\s*\(/gi,'Math.tan(').replace(/\blog\s*\(/gi,'Math.log10(').replace(/\bln\s*\(/gi,'Math.log(').replace(/\bexp\s*\(/gi,'Math.exp(').replace(/\babs\s*\(/gi,'Math.abs(');
            f=f.replace(/(\d|x|X|\))\s*(x|X|\()/g,'$1*$2').replace(/\)\s*(\d)/g,')*$1');
            if(!/^[0-9xX+\-*/().,\sA-Za-z_]+$/.test(f)) throw new Error('Fórmula no válida');
            return Function('x','"use strict";return ('+f+');')(x);
        }
        function crearEditorGrafica(el,config) {
            const titulo=String((config.layout||{}).title||'').replace(/<[^>]+>/g,'');
            const m=titulo.match(/f\s*\(\s*x\s*\)\s*=\s*(.+)$/i);
            const editor=document.createElement('details');editor.className='plot-editor';
            const formula=(config.formula|| (m?m[1]:'')).trim();
            const xmin=Number(config.xmin??-6),xmax=Number(config.xmax??6);
            let campos='';
            if(formula){
                campos=`<label>📌 Función <input class="plot-formula" value="${escaparAtributo(formula)}" placeholder="Ej.: x^2 - 4x + 3"></label><label>↔️ X mínimo <input class="plot-xmin" type="number" value="${xmin}" step=".5"></label><label>↔️ X máximo <input class="plot-xmax" type="number" value="${xmax}" step=".5"></label>`;
            }else{
                const first=config.data&&config.data[0]?config.data[0]:{};
                campos=`<label>📊 Título <input class="plot-title" value="${escaparAtributo(titulo||'Gráfica matemática')}"></label><label>↔️ Valores X <input class="plot-xvals" value="${escaparAtributo((first.x||[]).join(', '))}" placeholder="Ej.: 1, 2, 3"></label><label>↕️ Valores Y <input class="plot-yvals" value="${escaparAtributo((first.y||[]).join(', '))}" placeholder="Ej.: 2, 4, 6"></label>`;
            }
            editor.innerHTML=`<summary>✏️ Editar valores matemáticos</summary><div class="plot-editor-grid">${campos}<button type="button">🔄 Actualizar gráfico</button></div><div class="plot-editor-help">Cambia cada valor según su significado y pulsa “Actualizar gráfico” para ver el nuevo resultado.</div>`;
            editor.querySelector('button').onclick=()=>{
                try{
                    const nuevo=JSON.parse(JSON.stringify(config));nuevo.layout=nuevo.layout||{};
                    if(formula){
                        const f=editor.querySelector('.plot-formula').value.trim(),a=Number(editor.querySelector('.plot-xmin').value),b=Number(editor.querySelector('.plot-xmax').value);
                        if(!f||!Number.isFinite(a)||!Number.isFinite(b)||a>=b)throw 0;
                        const xs=[],ys=[],n=100;for(let i=0;i<=n;i++){const x=a+(b-a)*i/n,y=evaluarFormulaGrafica(f,x);xs.push(Number(x.toFixed(6)));ys.push(Number.isFinite(y)?Number(y.toFixed(6)):null);}
                        if(!nuevo.data||!nuevo.data[0])throw 0;nuevo.data[0].x=xs;nuevo.data[0].y=ys;nuevo.formula=f;nuevo.xmin=a;nuevo.xmax=b;nuevo.layout.title='Gráfica de f(x) = '+f;
                    }else{
                        const xv=editor.querySelector('.plot-xvals').value.split(',').map(Number).filter(Number.isFinite),yv=editor.querySelector('.plot-yvals').value.split(',').map(Number).filter(Number.isFinite);
                        if(!xv.length||!yv.length||xv.length!==yv.length||!nuevo.data||!nuevo.data[0])throw 0;nuevo.data[0].x=xv;nuevo.data[0].y=yv;nuevo.layout.title=editor.querySelector('.plot-title').value||'Gráfica matemática';
                    }
                    Plotly.react(el,nuevo.data,nuevo.layout,{responsive:true,displayModeBar:true,modeBarButtonsToRemove:['lasso2d','select2d']});
                }catch(e){alert('No se pudo actualizar la gráfica. Revisa los valores introducidos.');}
            };
            el.parentElement.appendChild(editor);
        }
        function escaparAtributo(s){return String(s).replace(/&/g,'&amp;').replace(/'/g,'&#39;').replace(/"/g,'&quot;');}
        function crearSVGMathViz(cfg){
            const W=720,H=380, pad=55, type=String(cfg.type||'').toLowerCase();
            const esc=escapeHtml; let svg=`<svg viewBox="0 0 ${W} ${H}" width="100%" height="360" xmlns="http://www.w3.org/2000/svg">`;
            const axis=(xmin,xmax,ymin,ymax)=>{const sx=x=>pad+(x-xmin)/(xmax-xmin)*(W-2*pad),sy=y=>H-pad-(y-ymin)/(ymax-ymin)*(H-2*pad); if(xmin<=0&&xmax>=0)svg+=`<line x1="${sx(0)}" y1="${pad}" x2="${sx(0)}" y2="${H-pad}" stroke="#78909c"/>`;if(ymin<=0&&ymax>=0)svg+=`<line x1="${pad}" y1="${sy(0)}" x2="${W-pad}" y2="${sy(0)}" stroke="#78909c"/>`;return {sx,sy};};
            if(type==='venn'){const sets=cfg.sets||{},A=sets.A||[],B=sets.B||[],inter=(sets.intersection||A.filter(x=>B.includes(x))).map(String);svg+=`<circle cx="300" cy="185" r="105" fill="#4aa3df" fill-opacity=".28" stroke="#2a6f97" stroke-width="2"/><circle cx="420" cy="185" r="105" fill="#ef6c9c" fill-opacity=".28" stroke="#ad416b" stroke-width="2"/>`;svg+=`<text x="245" y="70" font-size="22" font-weight="700" fill="#2a6f97">A</text><text x="475" y="70" font-size="22" font-weight="700" fill="#ad416b">B</text>`;svg+=`<text x="235" y="155" font-size="14">${esc(A.filter(x=>!inter.includes(String(x))).join(', '))}</text><text x="355" y="155" font-size="14" font-weight="700">${esc(inter.join(', '))}</text><text x="475" y="155" font-size="14">${esc(B.filter(x=>!inter.includes(String(x))).join(', '))}</text>`;svg+=`<text x="360" y="330" text-anchor="middle" font-size="15" fill="#546e7a">A ∩ B = {${esc(inter.join(', '))}}</text>`;
            }else if(type==='geometry'){const g=cfg.data||{},shape=g.shape||'triangle'; if(shape==='circle'){const r=Number(g.radius||80);svg+=`<circle cx="360" cy="190" r="${Math.min(r,130)}" fill="#4aa3df" fill-opacity=".2" stroke="#2a6f97" stroke-width="3"/><text x="360" y="190" text-anchor="middle" font-size="16">r = ${esc(g.radius)}</text>`;}else if(shape==='rectangle'){const w=Number(g.width||180),h=Number(g.height||100);svg+=`<rect x="${(W-w)/2}" y="${(H-h)/2}" width="${w}" height="${h}" fill="#4aa3df" fill-opacity=".18" stroke="#2a6f97" stroke-width="3"/><text x="360" y="${(H-h)/2-10}" text-anchor="middle">${esc(g.width)}</text><text x="${(W+w)/2+15}" y="${H/2}" transform="rotate(90 ${(W+w)/2+15} ${H/2})" text-anchor="middle">${esc(g.height)}</text>`;}else{svg+=`<polygon points="360,65 245,285 475,285" fill="#4aa3df" fill-opacity=".18" stroke="#2a6f97" stroke-width="3"/><text x="360" y="48" text-anchor="middle">A</text><text x="225" y="305">B</text><text x="485" y="305">C</text>`;}}
            else{const data=cfg.data||{},xmin=Number(data.xmin??-6),xmax=Number(data.xmax??6),ymin=Number(data.ymin??-6),ymax=Number(data.ymax??6);const {sx,sy}=axis(xmin,xmax,ymin,ymax);const points=data.points||[];if(type==='points'){points.forEach(p=>{const x=Number(p[0]),y=Number(p[1]);svg+=`<circle cx="${sx(x)}" cy="${sy(y)}" r="6" fill="#4aa3df"/><text x="${sx(x)+9}" y="${sy(y)-9}" font-size="13">(${esc(x)}, ${esc(y)})</text>`;});}else if(type==='vectors'){(data.vectors||[]).forEach(v=>{const x=Number(v[0]),y=Number(v[1]);const aid='arrow'+Math.random().toString(36).slice(2);svg+=`<defs><marker id="${aid}" markerWidth="8" markerHeight="8" refX="7" refY="4" orient="auto"><path d="M0,0 L8,4 L0,8 z" fill="#4aa3df"/></marker></defs>`;svg+=`<line x1="${sx(0)}" y1="${sy(0)}" x2="${sx(x)}" y2="${sy(y)}" stroke="#4aa3df" stroke-width="3" marker-end="url(#${aid})"/>`;});}else if(type==='inequality'){const poly=data.region||[];if(poly.length)svg+=`<polygon points="${poly.map(p=>`${sx(p[0])},${sy(p[1])}`).join(' ')}" fill="#4aa3df" fill-opacity=".25" stroke="#2a6f97"/>`;}
            }
            return svg+'</svg>';
        }
        function renderMathVizCard(el,cfg){
            const title=cfg.title||'Representación matemática';el.innerHTML=`<div class="mathviz-title">📐 ${escapeHtml(title)}</div><div class="mathviz-canvas">${crearSVGMathViz(cfg)}</div><div class="mathviz-note">Puedes modificar los valores con ✏️ para experimentar y aprender.</div>`;
            const ed=document.createElement('details');ed.className='mathviz-editor';const type=String(cfg.type||'').toLowerCase();
            let extra='',apply='';
            if(type==='function'||type==='graph'||type==='equation'){
                const f=cfg.formula||cfg.equation||'x^2';extra=`<label>📌 Función / ecuación<input class="mv-formula" value="${escaparAtributo(f)}" placeholder="Ej.: x^2 - 4x + 3"></label><label>↔️ X mínimo<input class="mv-xmin" type="number" value="${Number(cfg.xmin??cfg.data?.xmin??-6)}"></label><label>↔️ X máximo<input class="mv-xmax" type="number" value="${Number(cfg.xmax??cfg.data?.xmax??6)}"></label>`;apply=`nuevo.formula=ed.querySelector('.mv-formula').value;nuevo.xmin=Number(ed.querySelector('.mv-xmin').value);nuevo.xmax=Number(ed.querySelector('.mv-xmax').value);`;
            }else if(type==='venn'||type==='sets'){extra=`<label>🔵 Conjunto A<input class="mv-a" value="${escaparAtributo((cfg.sets?.A||[]).join(', '))}" placeholder="Ej.: 1, 2, 3, 4"></label><label>🔴 Conjunto B<input class="mv-b" value="${escaparAtributo((cfg.sets?.B||[]).join(', '))}" placeholder="Ej.: 3, 4, 5, 6"></label>`;apply=`nuevo.sets=nuevo.sets||{};nuevo.sets.A=ed.querySelector('.mv-a').value.split(',').map(x=>x.trim()).filter(Boolean);nuevo.sets.B=ed.querySelector('.mv-b').value.split(',').map(x=>x.trim()).filter(Boolean);nuevo.sets.intersection=nuevo.sets.A.filter(x=>nuevo.sets.B.includes(x));`;
            }else if(type==='geometry'){const g=cfg.data||{};extra=`<label>🔷 Figura<select class="mv-shape"><option value="triangle">Triángulo</option><option value="rectangle">Rectángulo</option><option value="circle">Círculo</option></select></label><label>↔️ Ancho<input class="mv-width" type="number" value="${Number(g.width??180)}"></label><label>↕️ Alto / radio<input class="mv-height" type="number" value="${Number(g.height??g.radius??100)}"></label>`;apply=`nuevo.data=nuevo.data||{};nuevo.data.shape=ed.querySelector('.mv-shape').value;nuevo.data.width=Number(ed.querySelector('.mv-width').value);nuevo.data.height=Number(ed.querySelector('.mv-height').value);nuevo.data.radius=Number(ed.querySelector('.mv-height').value);`;
            }else if(type==='points'){const pts=(cfg.data?.points||[]).map(p=>`(${p[0]}, ${p[1]})`).join(', ');extra=`<label>📍 Puntos (x, y)<input class="mv-points" value="${escaparAtributo(pts)}" placeholder="Ej.: (1,2), (3,4), (-2,1)"></label>`;apply=`nuevo.data=nuevo.data||{};nuevo.data.points=ed.querySelector('.mv-points').value.match(/\(?\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*\)?/g)?.map(v=>v.replace(/[()]/g,'').split(',').map(Number))||[];`;
            }else if(type==='vectors'||type==='vector'){const vs=(cfg.data?.vectors||[]).map(v=>`(${v[0]}, ${v[1]})`).join(', ');extra=`<label>➡️ Vectores (x, y)<input class="mv-vectors" value="${escaparAtributo(vs)}" placeholder="Ej.: (3,2), (-1,4)"></label>`;apply=`nuevo.data=nuevo.data||{};nuevo.data.vectors=ed.querySelector('.mv-vectors').value.match(/\(?\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*\)?/g)?.map(v=>v.replace(/[()]/g,'').split(',').map(Number))||[];`;
            }else{extra=`<label>🧮 Datos de la representación<textarea class="mv-json">${escapeHtml(JSON.stringify(cfg,null,2))}</textarea></label>`;apply=`nuevo=JSON.parse(ed.querySelector('.mv-json').value);`; }
            ed.innerHTML=`<summary>✏️ Editar valores matemáticos</summary><div class="math-editor-labeled">${extra}</div><button type="button">🔄 Actualizar gráfico</button><div class="mathviz-note">Los nombres indican qué representa cada valor. Cambia un valor y actualiza para observar cómo cambia la representación.</div>`;
            if(type==='geometry')ed.querySelector('.mv-shape').value=String(cfg.data?.shape||'triangle');
            ed.querySelector('button').onclick=()=>{try{let nuevo=JSON.parse(JSON.stringify(cfg));if(type==='function'||type==='graph'||type==='equation'){nuevo.formula=ed.querySelector('.mv-formula').value;nuevo.xmin=Number(ed.querySelector('.mv-xmin').value);nuevo.xmax=Number(ed.querySelector('.mv-xmax').value);}else if(type==='venn'||type==='sets'){nuevo.sets=nuevo.sets||{};nuevo.sets.A=ed.querySelector('.mv-a').value.split(',').map(x=>x.trim()).filter(Boolean);nuevo.sets.B=ed.querySelector('.mv-b').value.split(',').map(x=>x.trim()).filter(Boolean);nuevo.sets.intersection=nuevo.sets.A.filter(x=>nuevo.sets.B.includes(x));}else if(type==='geometry'){nuevo.data=nuevo.data||{};nuevo.data.shape=ed.querySelector('.mv-shape').value;nuevo.data.width=Number(ed.querySelector('.mv-width').value);nuevo.data.height=Number(ed.querySelector('.mv-height').value);nuevo.data.radius=Number(ed.querySelector('.mv-height').value);}else if(type==='points'){nuevo.data=nuevo.data||{};nuevo.data.points=(ed.querySelector('.mv-points').value.match(/\(?\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*\)?/g)||[]).map(v=>v.replace(/[()]/g,'').split(',').map(Number));}else if(type==='vectors'||type==='vector'){nuevo.data=nuevo.data||{};nuevo.data.vectors=(ed.querySelector('.mv-vectors').value.match(/\(?\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*\)?/g)||[]).map(v=>v.replace(/[()]/g,'').split(',').map(Number));}else{nuevo=JSON.parse(ed.querySelector('.mv-json').value);}renderMathVizCard(el,nuevo);}catch(e){alert('No se pudo actualizar. Revisa los valores introducidos.');}};el.appendChild(ed);
        }
        function renderizarMathVizPendientes(contenedor){contenedor.querySelectorAll('.mathviz-placeholder[data-mathviz]').forEach(el=>{try{const cfg=JSON.parse(el.getAttribute('data-mathviz'));el.className='mathviz-card';renderMathVizCard(el,cfg);}catch(e){el.innerHTML='<div style="padding:15px;color:#c62828">No se pudo mostrar la representación matemática.</div>';}});}
        // ========== PRESENTACIONES POWERPOINT ==========
        function esPedidoPresentacion(t) {
            const s = t.toLowerCase().normalize('NFD').replace(/[̀-ͯ]/g, '');
            if (/\b(que (es|son)|como se (hace|elabora)|tipos de|partes de)\b.*\b(presentacion|diapositiva)/.test(s)) return false;
            return /\b(presentacion(es)?|diapositivas?|powerpoint|power point|pptx|slides?|laminas)\b/.test(s) &&
                /\b(haz|hazme|crea|creame|genera|generame|prepara|preparame|elabora|armame|arma|necesito|quiero|puedes|me haces|disena)\b/.test(s);
        }
        function reducirImagen(file, max = 1800) {
            return new Promise((ok, fallo) => {
                const url = URL.createObjectURL(file), im = new Image();
                im.onload = () => {
                    const e = Math.min(1, max / Math.max(im.width, im.height)), c = document.createElement('canvas');
                    c.width = Math.round(im.width * e); c.height = Math.round(im.height * e);
                    const x = c.getContext('2d'); x.fillStyle = '#fff'; x.fillRect(0, 0, c.width, c.height); x.drawImage(im, 0, 0, c.width, c.height);
                    URL.revokeObjectURL(url);
                    c.toBlob(b => b ? ok(b) : fallo(new Error('No pude leer la imagen.')), 'image/jpeg', 0.86);
                };
                im.onerror = () => { URL.revokeObjectURL(url); fallo(new Error('Ese archivo no es una imagen compatible (usa JPG, PNG o WEBP).')); };
                im.src = url;
            });
        }
        function guardarMensajeMiku(envio, html) {
            const guardados = envio.hermana === currentSister ? chats : JSON.parse(localStorage.getItem('miku_chats_' + envio.hermana)) || {};
            if (!guardados[envio.id]) return;
            guardados[envio.id].push({ role: 'miku', html: html, hermana: envio.hermana });
            localStorage.setItem('miku_chats_' + envio.hermana, JSON.stringify(guardados));
            if (envio.hermana === currentSister) renderizarHistorial();
        }
        async function presentacionPost(url, cuerpo) {
            const opciones = { method: 'POST', headers: { 'X-CSRFToken': csrfToken }, body: cuerpo };
            if (typeof cuerpo === 'string') opciones.headers['Content-Type'] = 'application/json';
            const r = await fetch(url, opciones);
            if (r.status === 429) return { error: 'Has pedido muchas presentaciones. Espera un rato. 💙' };
            return await r.json();
        }
        async function presentacion(mensaje, idPensando, envio, imagenes) {
            const destino = document.getElementById(idPensando);
            const nombre = escapeHtml(envio.hermana);
            const chatDiv = document.getElementById('chat');
            destino.innerHTML = `<b>${nombre}:</b> <div class="pres"></div>`;
            const caja = destino.querySelector('.pres');
            const fin = texto => { caja.innerHTML = `<div class="pres-error">${escapeHtml(texto)}</div>`; };
            try {
                const inicio = await presentacionPost('/presentacion/planear', JSON.stringify({ mensaje, hermana: envio.hermana, imagenes }));
                if (inicio.error) return fin(inicio.error);
                if (inicio.preguntar) {
                    caja.innerHTML = `<div class="pres-titulo">📊 Antes de empezar</div><div class="pres-resumen">¿Cómo quieres tus diapositivas?</div>
                        <div class="pres-acciones"><button class="pres-crear" data-m="con">🖼️ Con imágenes</button><button class="pres-sin" data-m="sin">📝 Solo texto, gráficos y diagramas</button></div>
                        <div class="pres-ayuda"><b>Con imágenes:</b> te daré la lista de las que necesito para que las busques y las subas.<br><b>Solo texto:</b> sin imágenes; usaré letras, gráficos, tablas, líneas de tiempo y mapas.</div>`;
                    caja.querySelectorAll('button').forEach(b => b.onclick = () => presentacion(mensaje, idPensando, envio, b.dataset.m));
                    return;
                }
                await seguirPresentacion(inicio.id, caja, envio, chatDiv);
            } catch (e) { console.error(e); fin('No pude conectar con el servidor. Inténtalo otra vez. 💙'); }
        }
        function pintarProgreso(caja, d, etiqueta) {
            const pasos = d.pasos.map((p, i) => `<div class="pres-paso ${p.estado}" data-paso="${i}"><span>${p.estado === 'hecho' ? '✔' : p.estado === 'activo' ? '◉' : '○'}</span> <b>${escapeHtml(p.hermana)}</b> · ${escapeHtml(p.nombre)}</div>`).join('');
            if (!caja.querySelector('.pres-reloj')) {
                caja.innerHTML = `<div class="pres-titulo">📊 ${etiqueta}</div><div class="pres-reloj"><span class="pres-tiempo">--:--</span><small class="pres-nota">Tiempo estimado inicial; no se reinicia durante esta fase.</small></div><div class="pres-barra"><i></i></div><div class="pres-pasos">${pasos}</div><div class="pres-msg"></div>`;
            } else {
                const contenedor = caja.querySelector('.pres-pasos');
                if (contenedor) contenedor.innerHTML = pasos;
                const titulo = caja.querySelector('.pres-titulo'); if (titulo) titulo.textContent = '📊 ' + etiqueta;
            }
            const msg = caja.querySelector('.pres-msg'); if (msg) msg.textContent = d.mensaje || '';
        }
        function seguirPresentacion(id, caja, envio, chatDiv) {
            return new Promise(resolve => {
                let fin = 0, total = 0, reloj = null, faseActual = null;
                const tic = () => {
                    const t = caja.querySelector('.pres-tiempo'), b = caja.querySelector('.pres-barra i');
                    if (!t) return;
                    const falta = Math.max(0, Math.round((fin - Date.now()) / 1000));
                    t.textContent = falta > 0 ? `${Math.floor(falta / 60)}:${String(falta % 60).padStart(2, '0')}` : 'Terminando…';
                    if (b && total) b.style.width = Math.min(96, Math.max(4, 100 * (1 - (fin - Date.now()) / 1000 / total))) + '%';
                };
                const sondear = async () => {
                    let d;
                    try { d = await (await fetch('/presentacion/estado/' + id)).json(); } catch (e) { return setTimeout(sondear, 3000); }
                    if (d.estado === 'planeando' || d.estado === 'creando') {
                        if (faseActual !== d.estado) {
                            faseActual = d.estado;
                            caja.dataset.fase = d.estado;
                            total = Math.max(1, Number(d.eta || 1));
                            fin = Date.now() + total * 1000;
                            clearInterval(reloj);
                            reloj = setInterval(tic, 500);
                        }
                        pintarProgreso(caja, d, d.estado === 'planeando' ? 'Preparando tu presentación' : 'Creando tu PowerPoint');
                        tic();
                        chatDiv.scrollTop = chatDiv.scrollHeight;
                        return setTimeout(sondear, 1500);
                    }
                    clearInterval(reloj);
                    if (d.estado === 'esperando_imagenes') { pintarPlan(caja, id, d, envio, chatDiv, sondear); }
                    else if (d.estado === 'listo') { pintarListo(caja, id, d, envio); resolve(); }
                    else { caja.innerHTML = `<div class="pres-error">${escapeHtml(d.error || 'Algo salió mal.')}</div>`; resolve(); }
                    chatDiv.scrollTop = chatDiv.scrollHeight;
                };
                sondear();
            });
        }
        function pintarPlan(caja, id, d, envio, chatDiv, sondear) {
            const p = d.plan, imgs = {};
            const opciones = p.estilos.map(e => `<option value="${escapeHtml(e)}" ${e === p.estilo ? 'selected' : ''}>${escapeHtml(e)}${e === p.estilo ? ' (sugerido)' : ''}</option>`).join('');
            const lista = p.diapositivas.map(s => `<span><b>${s.n}.</b> ${escapeHtml(s.titulo)}</span>`).join('');
            const filas = p.imagenes.map(im => `<div class="pres-slot" data-id="${im.id}"><div class="pres-num">${im.id}</div><div class="pres-info"><b>${escapeHtml(im.nombre)}</b><small>${escapeHtml(im.descripcion)} · ${escapeHtml(im.orientacion)} · diapositiva ${im.diapositiva}</small><a class="pres-buscar" target="_blank" rel="noopener noreferrer" href="https://www.google.com/search?tbm=isch&q=${encodeURIComponent(im.nombre)}">🔎 Buscar en Google</a></div><div class="pres-miniatura"></div><label class="pres-boton">Subir<input type="file" accept="image/*" hidden></label></div>`).join('');
            caja.innerHTML = `<div class="pres-titulo">📊 «${escapeHtml(p.titulo)}»</div>
                <div class="pres-resumen">Ya tengo el boceto: <b>${p.diapositivas.length} diapositivas</b>${p.sin_imagenes ? ' <i>(solo texto, gráficos y diagramas, sin imágenes)</i>' : p.imagenes.length ? ` y necesito <b>${p.imagenes.length} imagen${p.imagenes.length > 1 ? 'es' : ''}</b>` : ' (no necesita imágenes)'}.</div>
                <details class="pres-detalle"><summary>Ver las diapositivas</summary><div class="pres-lista">${lista}</div></details>
                ${p.imagenes.length ? `<div class="pres-ayuda">Busca estas imágenes en Google, descárgalas y súbelas aquí. Puedes subirlas una por una o todas juntas (se asignan en orden). Si te falta alguna, dejaré el espacio preparado.</div><div class="pres-slots">${filas}</div>
                <label class="pres-boton grande">📁 Subir varias imágenes<input class="pres-varias" type="file" accept="image/*" multiple hidden></label><div class="pres-contador"></div>` : ''}
                <div class="pres-fila"><label>🎨 Estilo <select class="pres-estilo">${opciones}</select></label></div>
                <div class="pres-acciones"><button class="pres-crear">✨ Crear presentación</button>${p.imagenes.length ? '<button class="pres-sin">Crear sin imágenes</button>' : ''}</div><div class="pres-error" style="display:none"></div>`;
            const aviso = caja.querySelector('.pres-error');
            const contar = () => { const c = caja.querySelector('.pres-contador'); if (c) { const n = Object.keys(imgs).length; c.textContent = `Imágenes cargadas: ${n} de ${p.imagenes.length}` + (n < p.imagenes.length ? ' · las que falten quedarán como espacio vacío.' : ' · ¡completo! 🎉'); } };
            const poner = async (id, archivo) => {
                try {
                    const b = await reducirImagen(archivo); imgs[id] = b;
                    const fila = caja.querySelector(`.pres-slot[data-id="${id}"]`), m = fila.querySelector('.pres-miniatura');
                    m.innerHTML = `<img src="${URL.createObjectURL(b)}" alt="">`; fila.classList.add('lleno'); aviso.style.display = 'none';
                } catch (e) { aviso.textContent = e.message; aviso.style.display = 'block'; }
                contar();
            };
            caja.querySelectorAll('.pres-slot input').forEach(inp => inp.onchange = () => { if (inp.files[0]) poner(inp.closest('.pres-slot').dataset.id, inp.files[0]); inp.value = ''; });
            const varias = caja.querySelector('.pres-varias');
            if (varias) varias.onchange = async () => {
                const libres = p.imagenes.map(i => String(i.id)).filter(i => !imgs[i]);
                const arch = [...varias.files].sort((a, b) => a.name.localeCompare(b.name, undefined, { numeric: true }));
                for (let k = 0; k < Math.min(arch.length, libres.length); k++) await poner(libres[k], arch[k]);
                if (arch.length > libres.length) { aviso.textContent = `Subiste ${arch.length} imágenes, pero solo hacen falta ${p.imagenes.length}. Usé las primeras.`; aviso.style.display = 'block'; }
                varias.value = '';
            };
            contar();
            const crear = async modo => {
                caja.querySelectorAll('button').forEach(b => b.disabled = true);
                const fd = new FormData();
                fd.append('estilo', caja.querySelector('.pres-estilo').value); fd.append('modo', modo);
                if (modo === 'con') Object.entries(imgs).forEach(([i, b]) => fd.append('img_' + i, b, 'imagen' + i + '.jpg'));
                try {
                    const r = await presentacionPost('/presentacion/crear/' + id, fd);
                    if (r.error) { caja.innerHTML = `<div class="pres-error">${escapeHtml(r.error)}</div>`; return; }
                    await seguirPresentacion(id, caja, envio, chatDiv);
                } catch (e) { caja.innerHTML = '<div class="pres-error">No pude conectar con el servidor. 💙</div>'; }
            };
            caja.querySelector('.pres-crear').onclick = () => crear('con');
            const sin = caja.querySelector('.pres-sin'); if (sin) sin.onclick = () => crear('sin');
        }
        function pintarListo(caja, id, d, envio) {
            const r = d.revision, url = '/presentacion/descargar/' + id;
            const notas = [`${d.total} diapositivas · estilo ${escapeHtml(d.estilo)}`, r.con_imagen ? `${r.con_imagen} con tus imágenes` : '', r.pendientes ? `${r.pendientes} espacio(s) de imagen pendientes` : '',
                r.corregidas ? `${r.corregidas} diapositiva(s) ajustada(s) en la revisión` : 'Revisión: todo bien colocado ✔'].filter(Boolean).join(' · ');
            caja.innerHTML = `<div class="pres-titulo">✅ ¡Tu presentación está lista!</div><div class="pres-resumen"><b>«${escapeHtml(d.titulo)}»</b><br>${notas}</div>
                <a class="pres-descarga" href="${url}" download>⬇️ Descargar PowerPoint (.pptx)</a>
                <div class="pres-ayuda">Se abre y se edita en PowerPoint, y cada diapositiva trae un guion para exponer en las notas. Descárgala ahora: el archivo se guarda en el servidor solo por 1 hora.</div>`;
            guardarMensajeMiku(envio, `<div class="md-p">📊 Presentación <b>«${escapeHtml(d.titulo)}»</b> (${d.total} diapositivas). <a href="${url}" download>Descargar .pptx</a> (disponible 1 hora).</div>`);
        }

        function procesarRespuestaConGraficos(texto) {
            const graficas=[],visuals=[],studies=[];
            const poner=(arr,html,prefix)=>{
                const i=arr.length,id=prefix+'-'+Math.random().toString(36).slice(2,11);
                arr.push(html.trim());
                return `@@@${prefix.toUpperCase()}_${i}@@@`;
            };
            // Acepta ```studyviz, ``` studyviz y bloques JSON que contienen type: studyviz.
            texto=texto.replace(/```[ \t]*(studyviz|studyviz\s+json)\s*\n?([\s\S]*?)(?:```|$)/gi,(m,t,j)=>poner(studies,j,'SV'));
            texto=texto.replace(/```[ \t]*(plotly|plotly\s+json)\s*\n?([\s\S]*?)```/gi,(m,t,j)=>poner(graficas,j,'PLOT'));
            texto=texto.replace(/```[ \t]*(mathviz|mathviz\s+json)\s*\n?([\s\S]*?)```/gi,(m,t,j)=>poner(visuals,j,'MV'));
            // Fallback: si el modelo puso el JSON como ```json, detectamos su type sin convertir otros JSON.
            texto=texto.replace(/```[ \t]*json\s*\n?([\s\S]*?)```/gi,(m,j)=>{
                try{
                    const cfg=JSON.parse(j.trim()),type=String(cfg?.type||'').toLowerCase();
                    if(['conceptmap','mindmap','hierarchy','knowledge','relations','timeline','compare','matrix','causeeffect','process','cycle','flashcards','quiz','exam','practice','procedure','summary','studyguide','studyplan','lab','progress'].includes(type)||type==='brainstorm') return poner(studies,j,'SV');
                    if(['venn','sets','geometry','points','vectors','vector','function','graph','equation','inequality','statistics','coordinate','coordinates','analyticgeometry','trigonometry','probability'].includes(type)) return poner(visuals,j,'MV');
                    if(cfg?.data && Array.isArray(cfg.data.data)) return poner(graficas,j,'PLOT');
                }catch(e){}
                return m;
            });
            texto=limpiarMarkdownVisual(texto);
            graficas.forEach((json,i)=>{const id='plot-'+Math.random().toString(36).substr(2,9);texto=texto.replace(`@@@PLOT_${i}@@@`,()=>`<div class="plotly-placeholder" id="${id}" data-plotly='${json.replace(/'/g,"&#39;")}'>📊 Cargando gráfica interactiva...</div>`);});
            visuals.forEach((json,i)=>{const id='mv-'+Math.random().toString(36).substr(2,9);texto=texto.replace(`@@@MV_${i}@@@`,()=>`<div class="mathviz-placeholder" id="${id}" data-mathviz='${json.replace(/'/g,"&#39;")}'>📐 Cargando representación matemática...</div>`);});
            studies.forEach((json,i)=>{const id='sv-'+Math.random().toString(36).substr(2,9);texto=texto.replace(`@@@SV_${i}@@@`,()=>`<div class="studyviz-placeholder" id="${id}" data-studyviz='${json.replace(/'/g,"&#39;")}'>🧠 Cargando mapa/diagrama...</div>`);});
            return texto;
        }
        async function escribirRespuestaProgresiva(el,html,hermana) {
            el.innerHTML = `<b>${escapeHtml(hermana)}:</b> ${html}`;
            const bloques = [...el.children].slice(1);
            bloques.forEach(b => b.style.display = 'none');
            for (const bloque of bloques) {
                bloque.style.display = '';
                const chat = el.closest('#chat');
                if (chat) chat.scrollTop = chat.scrollHeight;
                await new Promise(r => setTimeout(r, 60));
            }
        }
        function renderizarPlotsPendientes(contenedor) {
            if(!window.Plotly)return;
            contenedor.querySelectorAll('.plotly-placeholder[data-plotly]').forEach(el=>{
                if(el.dataset.renderizado==='1')return;
                try{
                    const config=JSON.parse(el.getAttribute('data-plotly'));el.innerHTML='';el.classList.remove('plotly-placeholder');el.classList.add('plotly-graph-div');el.dataset.renderizado='1';
                    Plotly.newPlot(el,config.data||[],config.layout||{},{responsive:true,displayModeBar:true,modeBarButtonsToRemove:['lasso2d','select2d']}).then(()=>crearEditorGrafica(el,config));
                }catch(err){el.innerHTML='<div style="padding:15px;color:#c62828;background:#fff3f3;border-radius:8px;">No se pudo renderizar la gráfica. (Error de formato)</div>';console.warn('Error Plotly:',err);}
            });
        }

        // ========== 21 HERRAMIENTAS VISUALES DE ESTUDIO ==========
        function studyvizEsc(v){return escapeHtml(String(v??''));}
        const TIPOS_MAPA = ['conceptmap','mindmap','hierarchy','knowledge','relations','network','diagram','brainstorm'];
        const FORMAS_MAPA = ['Árbol', 'Raíces', 'Horizontal', 'Dos lados', 'Escalonado', 'Llaves', 'Columnas', 'Panal', 'Araña', 'Flor', 'Burbujas', 'Constelación'];
        // fondo del mapa, relleno de las casillas, color de los números y colores de las ramas
        const TEMAS_MAPA = {
            'Colores':  { fondo: '#ffffff', relleno: '#ffffff', colores: ['#2a6f97', '#d6336c', '#2b8a3e', '#d9480f', '#6741d9', '#0b7285', '#8d6200'] },
            'Pastel':   { fondo: '#fffaf3', relleno: null, numero: '#343a40', colores: ['#7aa2f7', '#f783ac', '#69db7c', '#ffa94d', '#b197fc', '#66d9e8', '#fcc419'] },
            'Sakura':   { fondo: '#fff0f6', relleno: '#ffffff', colores: ['#a61e4d', '#d6336c', '#c2255c', '#9c36b5', '#e64980', '#862e9c', '#b0306a'] },
            'Océano':   { fondo: '#e7f5ff', relleno: '#ffffff', colores: ['#0b3d66', '#1864ab', '#0b7285', '#1971c2', '#087f5b', '#364fc7', '#0c8599'] },
            'Noche':    { fondo: '#14172b', relleno: '#222743', colores: ['#74c0fc', '#ff8fab', '#8ce99a', '#ffc078', '#c0a6ff', '#66e3f0', '#ffe066'] },
            'Pizarra':  { fondo: '#1f4a3a', relleno: '#285c49', colores: ['#ffffff', '#ffe066', '#ffc9de', '#b2f2bb', '#a5d8ff', '#ffd8a8', '#e5dbff'] },
        };

        // Convierte cualquiera de los formatos que devuelve la IA en un solo árbol.
        function arbolDelMapa(cfg) {
            const d = cfg.data || cfg;
            const lista = v => Array.isArray(v) ? v : v && typeof v === 'object' ? Object.entries(v).map(([k, x]) =>
                Array.isArray(x) ? { label: k, children: x } : typeof x === 'object' && x ? { label: k, ...x } : { label: k, description: x }) : [];
            const nombre = n => String(typeof n === 'object' && n ? n.label ?? n.name ?? n.title ?? n.text ?? n.topic ?? n.idea ?? n.id ?? '' : n);
            const detalle = n => String(n?.description ?? n?.detail ?? n?.info ?? n?.descripcion ?? '');
            const hijos = n => lista(n?.children ?? n?.branches ?? n?.subnodes ?? n?.subtopics ?? n?.items ?? n?.ideas);
            const crear = n => ({ t: nombre(n), d: detalle(n), h: hijos(n).map(crear) });
            const principal = d.root ?? d.central ?? d.main ?? d.centralIdea ?? d.mainIdea;
            const enlaces = lista(d.links ?? d.edges ?? d.connections ?? d.relations);
            const nodos = lista(d.branches ?? d.nodes ?? d.ideas ?? d.items ?? d.concepts ?? d.topics ?? d.children);
            if (!enlaces.length) {
                const raiz = typeof principal === 'object' && principal ? crear(principal) : { t: String(principal || cfg.title || 'Tema'), d: detalle(d), h: [] };
                raiz.h.push(...nodos.map(crear));
                return raiz;
            }
            // Formato de red (nodos y conexiones): se arma un árbol desde el tema central.
            const claves = new Map();
            const items = nodos.map((n, i) => {
                const item = { ...crear(n), h: [] };
                [n?.id, n?.key, nombre(n), i].forEach(k => { if (k !== undefined && !claves.has(String(k))) claves.set(String(k), item); });
                return item;
            });
            const buscar = k => claves.get(String(typeof k === 'object' && k ? k.id ?? nombre(k) : k));
            const pares = enlaces.map(e => [buscar(e.source ?? e.from), buscar(e.target ?? e.to)]).filter(([a, b]) => a && b && a !== b);
            const raiz = (principal !== undefined && buscar(principal)) || items.find(n => pares.some(p => p[0] === n) && !pares.some(p => p[1] === n))
                || (principal ? { t: nombre(principal), d: '', h: [] } : items[0]) || { t: cfg.title || 'Tema', d: '', h: [] };
            const vistos = new Set([raiz]), cola = [raiz];
            while (cola.length) {
                const actual = cola.shift();
                pares.filter(p => p[0] === actual && !vistos.has(p[1])).forEach(([, hijo]) => { vistos.add(hijo); actual.h.push(hijo); cola.push(hijo); });
                if (!cola.length) { const suelto = items.find(n => !vistos.has(n)); if (suelto) { vistos.add(suelto); raiz.h.push(suelto); cola.push(suelto); } }
            }
            return raiz;
        }

        // Solo lo más importante: 6 ideas principales, 3 detalles por idea y 2 apoyos por detalle.
        function resumirMapa(n, nivel = 0) {
            n.h = nivel < 3 ? n.h.slice(0, [6, 3, 2][nivel]) : [];
            n.h.forEach(h => resumirMapa(h, nivel + 1));
            return n;
        }

        // Numera los conceptos y guarda a qué rama pertenece cada uno.
        function numerarMapa(raiz) {
            const nodos = [];
            (function recorrer(n, nivel, padre, rama) {
                Object.assign(n, { nivel, padre, rama, numero: nodos.length + 1 });
                nodos.push(n);
                n.h.forEach((h, i) => recorrer(h, nivel + 1, n, nivel ? rama : i + 1));
            })(raiz, 0, null, 0);
            return nodos;
        }

        function estiloNodo(n, tema) {
            const color = tema.colores[n.rama ? (n.rama - 1) % (tema.colores.length - 1) + 1 : 0];
            if (!n.nivel) return { color, relleno: color, numero: tema.fondo };
            return { color, relleno: tema.relleno || color + '40', numero: tema.numero || color };
        }

        function dibujarMapa(raiz, forma, nombreTema) {
            const tema = TEMAS_MAPA[nombreTema], nodos = numerarMapa(raiz);
            let hojas = 0, fondoNivel = 0;
            (function medir(n) {
                fondoNivel = Math.max(fondoNivel, n.nivel);
                n.h.forEach(medir);
                n.pos = n.h.length ? (n.h[0].pos + n.h[n.h.length - 1].pos) / 2 : hojas++;
            })(raiz);
            const angulo = n => 2 * Math.PI * (n.pos + 0.5) / Math.max(hojas, 1) - Math.PI / 2;
            const radio = Math.max(105, hojas * 70 / (2 * Math.PI * Math.max(fondoNivel, 1)));
            const polar = (n, r) => { n.x = Math.cos(angulo(n)) * r; n.y = Math.sin(angulo(n)) * r; };
            const descendientes = n => n.h.flatMap(h => [h, ...descendientes(h)]);
            const fondos = [];   // adornos que van detrás de las líneas
            let margen = 50;

            if (forma === 'Árbol') nodos.forEach(n => { n.x = n.pos * 72; n.y = n.nivel * 105; });
            else if (forma === 'Raíces') nodos.forEach(n => { n.x = n.pos * 74; n.y = -n.nivel * 115 - (n.nivel ? Math.abs(n.pos - raiz.pos) * 6 : 0); });
            else if (forma === 'Panal') nodos.forEach(n => { n.x = n.pos * 72; n.y = n.nivel * 112 + (Math.round(n.pos) % 2) * 22; });
            else if (forma === 'Horizontal' || forma === 'Llaves') nodos.forEach(n => { n.x = n.nivel * (forma === 'Llaves' ? 120 : 150); n.y = n.pos * 60; });
            else if (forma === 'Escalonado') nodos.forEach((n, i) => { n.x = n.nivel * 100; n.y = i * 54; });
            else if (forma === 'Dos lados') {
                const corte = Math.ceil(raiz.h.length / 2);
                raiz.x = 0; raiz.y = 0;
                [[raiz.h.slice(0, corte), 1], [raiz.h.slice(corte), -1]].forEach(([ramas, lado]) => {
                    let fila = 0;
                    const colocar = n => {
                        n.h.forEach(colocar);
                        n.x = lado * n.nivel * 125;
                        n.y = n.h.length ? (n.h[0].y + n.h[n.h.length - 1].y) / 2 : fila++ * 60;
                    };
                    ramas.forEach(colocar);
                    ramas.flatMap(r => [r, ...descendientes(r)]).forEach(n => n.y -= (fila - 1) * 30);
                });
            } else if (forma === 'Columnas') {
                let inicio = 0;
                raiz.h.forEach(r => {
                    const grupo = [r, ...descendientes(r)];
                    const ancho = 100 + (Math.max(...grupo.map(n => n.nivel)) - 1) * 28;
                    grupo.forEach((n, i) => { n.x = inicio + 46 + (n.nivel - 1) * 28; n.y = 110 + i * 56; });
                    const color = estiloNodo(r, tema).color;
                    fondos.push(`<rect x="${inicio + 4}" y="74" width="${ancho - 8}" height="${grupo.length * 56 + 14}" rx="16" fill="${color}" opacity="0.14"/>`);
                    inicio += ancho;
                });
                raiz.x = inicio / 2; raiz.y = 0;
            } else if (forma === 'Burbujas') {
                const anillo = Math.max(170, raiz.h.length * 190 / (2 * Math.PI));
                raiz.x = 0; raiz.y = 0;
                raiz.h.forEach((r, i) => {
                    const a = 2 * Math.PI * i / raiz.h.length - Math.PI / 2;
                    r.x = Math.cos(a) * anillo; r.y = Math.sin(a) * anillo;
                    const alrededor = (p, direccion, distancia) => p.h.forEach((h, j) => {
                        const b = direccion + (j - (p.h.length - 1) / 2) * 1.25;
                        h.x = p.x + Math.cos(b) * distancia; h.y = p.y + Math.sin(b) * distancia;
                        alrededor(h, b, 68);
                    });
                    alrededor(r, a, 76);
                });
            } else nodos.forEach((n, i) => polar(n, radio * n.nivel * (forma === 'Constelación' && n.nivel ? 1 + ((i * 37) % 7 - 3) * 0.05 : 1)));

            // En las formas redondas se separan las casillas que hayan quedado encimadas.
            if (['Araña', 'Flor', 'Burbujas', 'Constelación'].includes(forma)) {
                for (let vuelta = 0; vuelta < 400; vuelta++) {
                    let movido = false;
                    for (let i = 0; i < nodos.length; i++) for (let j = i + 1; j < nodos.length; j++) {
                        const a = nodos[i], b = nodos[j];
                        let dx = b.x - a.x, dy = b.y - a.y, dist = Math.hypot(dx, dy);
                        const minimo = i ? 70 : 76;
                        if (dist >= minimo) continue;
                        if (!dist) { dx = 1; dy = j % 3 - 1; dist = Math.hypot(dx, dy); }
                        const paso = (minimo - Math.hypot(b.x - a.x, b.y - a.y) + 1) / (i ? 2 : 1);
                        if (i) { a.x -= dx / dist * paso; a.y -= dy / dist * paso; }
                        b.x += dx / dist * paso; b.y += dy / dist * paso;
                        movido = true;
                    }
                    if (!movido) break;
                }
            }
            if (forma === 'Flor') raiz.h.forEach(r => {
                const largo = Math.hypot(r.x, r.y), giro = Math.atan2(r.y, r.x) * 180 / Math.PI, color = estiloNodo(r, tema).color;
                fondos.push(`<ellipse cx="${r.x / 2}" cy="${r.y / 2}" rx="${largo / 2 + 34}" ry="38" transform="rotate(${giro} ${r.x / 2} ${r.y / 2})" fill="${color}" opacity="0.2"/>`);
                margen = 75;
            });
            if (forma === 'Burbujas') raiz.h.forEach(r => {
                const alcance = Math.max(0, ...descendientes(r).map(n => Math.hypot(n.x - r.x, n.y - r.y))) + 40, color = estiloNodo(r, tema).color;
                fondos.push(`<circle cx="${r.x}" cy="${r.y}" r="${alcance}" fill="${color}" opacity="0.14"/>`);
                margen = Math.max(margen, alcance + 10);
            });

            const lineas = nodos.filter(n => n.padre).map(n => {
                const p = n.padre, color = estiloNodo(n, tema).color, mx = (p.x + n.x) / 2, my = (p.y + n.y) / 2;
                let camino = `M${p.x},${p.y} L${n.x},${n.y}`, grosor = 2.5, extra = '';
                if (forma === 'Árbol') camino = `M${p.x},${p.y} V${my} H${n.x} V${n.y}`;
                if (forma === 'Raíces') { camino = `M${p.x},${p.y} C${p.x},${my} ${n.x},${my} ${n.x},${n.y}`; grosor = Math.max(2.5, 9 - n.nivel * 2.5); }
                if (forma === 'Horizontal' || forma === 'Dos lados') camino = `M${p.x},${p.y} C${mx},${p.y} ${mx},${n.y} ${n.x},${n.y}`;
                if (forma === 'Escalonado') camino = `M${p.x},${p.y} V${n.y} H${n.x}`;
                if (forma === 'Columnas') camino = p.nivel ? `M${p.x},${p.y} V${n.y} H${n.x}` : `M${p.x},${p.y} V42 H${n.x} V${n.y}`;
                if (forma === 'Constelación') { grosor = 1.8; extra = ' stroke-dasharray="3 5"'; }
                if (forma === 'Flor' || forma === 'Burbujas') grosor = 1.8;
                if (forma === 'Llaves') {
                    if (n !== p.h[0]) return '';
                    const x = p.x + 62, arriba = n.y - 18, abajo = p.h[p.h.length - 1].y + 18, medio = p.y;
                    camino = `M${x + 22},${arriba} Q${x},${arriba} ${x},${arriba + 10} L${x},${medio - 10} Q${x},${medio} ${x - 14},${medio} Q${x},${medio} ${x},${medio + 10} L${x},${abajo - 10} Q${x},${abajo} ${x + 22},${abajo}`;
                }
                return `<path d="${camino}" fill="none" stroke="${color}" stroke-width="${grosor}"${extra}/>`;
            }).join('');

            const poligono = (n, puntos, r1, r2) => Array.from({ length: puntos }, (_, i) => {
                const a = 2 * Math.PI * i / puntos - Math.PI / 2, r = i % 2 ? r2 : r1;
                return `${n.x + Math.cos(a) * r},${n.y + Math.sin(a) * r}`;
            }).join(' ');
            const cajas = nodos.map(n => {
                const e = estiloNodo(n, tema), pintura = `fill="${e.relleno}" stroke="${e.color}" stroke-width="3"`;
                const grande = n.nivel ? 0 : 6;
                let figura = `<rect x="${n.x - 28}" y="${n.y - 20}" width="56" height="40" rx="10" ${pintura}/>`;
                if (['Araña', 'Flor', 'Burbujas', 'Raíces'].includes(forma)) figura = `<circle cx="${n.x}" cy="${n.y}" r="${(n.nivel ? 24 : 30)}" ${pintura}/>`;
                if (forma === 'Panal') figura = `<polygon points="${poligono(n, 6, 30 + grande, 30 + grande)}" ${pintura}/>`;
                if (forma === 'Constelación') figura = `<polygon points="${poligono(n, 16, 32 + grande, 24 + grande)}" ${pintura} stroke-linejoin="round"/>`;
                // Las casillas opacas de fondo evitan que las líneas tapen el número en el tema Pastel.
                const base = tema.relleno ? '' : figura.replace(pintura, `fill="${tema.fondo}"`);
                return `<g class="mapa-nodo" data-n="${n.numero}" data-x="${n.x}" data-y="${n.y}">${base}${figura}` +
                    `<text x="${n.x}" y="${n.y + 7}" text-anchor="middle" font-size="20" font-weight="bold" fill="${e.numero}">${n.numero}</text></g>`;
            }).join('');

            const xs = nodos.map(n => n.x), ys = nodos.map(n => n.y);
            const x0 = Math.min(...xs) - margen, y0 = Math.min(...ys) - margen;
            const ancho = Math.max(...xs) - x0 + margen, alto = Math.max(...ys) - y0 + margen;
            return `<svg viewBox="${x0} ${y0} ${ancho} ${alto}" data-ancho="${ancho}" role="img" aria-label="Mapa numerado">${fondos.join('')}${lineas}${cajas}</svg>`;
        }

        function mapaNumerado(el, cfg) {
            const raiz = resumirMapa(arbolDelMapa(cfg)), nodos = numerarMapa(raiz);
            const mental = ['mindmap', 'brainstorm'].includes(String(cfg.type).toLowerCase());
            const clave = 'miku_diseno_' + (mental ? 'mental' : 'conceptual');
            const temas = Object.keys(TEMAS_MAPA);
            let forma = mental ? 'Flor' : 'Árbol', tema = mental ? 'Pastel' : 'Colores', grande = false;
            try {
                const g = JSON.parse(localStorage.getItem(clave));
                if (FORMAS_MAPA.includes(g?.forma) && TEMAS_MAPA[g?.tema]) ({ forma, tema } = g);
            } catch (e) { /* sin diseño guardado */ }
            const etiquetas = ['🎯 Tema central', '⭐ Idea importante'];
            const info = nodos.map(n => `<div class="mapa-fila nivel-${Math.min(n.nivel, 3)}" data-n="${n.numero}"><span>${n.numero}</span><div>` +
                (etiquetas[n.nivel] ? `<small>${etiquetas[n.nivel]}</small>` : '') +
                `<strong>${studyvizEsc(n.t)}</strong>${n.d ? ': ' + studyvizEsc(n.d) : ''}</div></div>`).join('');
            const chips = (grupo, nombres) => nombres.map(x => `<button type="button" data-${grupo}="${x}">${x}</button>`).join('');
            // En una investigación los números ya están dentro del texto.
            const mensaje = (cfg.marcado && el.closest('.mensaje')) || el;
            el.innerHTML = `<div class="studyviz-head">🧠 ${studyvizEsc(cfg.title || 'Mapa')}</div><div class="studyviz-body">` +
                (cfg.marcado ? '' : `<div class="mapa-titulo">📚 Información importante</div>${info}`) +
                `<div class="mapa-titulo">🗺️ Mapa: cada número muestra dónde va el concepto (toca uno para ubicarlo)</div>` +
                `<div class="mapa-opciones"><b>Forma:</b>${chips('forma', FORMAS_MAPA)}</div>` +
                `<div class="mapa-opciones"><b>Colores:</b>${chips('tema', temas)}</div>` +
                `<div class="mapa-opciones"><button type="button" class="mapa-boton" data-accion="siguiente"></button>` +
                `<button type="button" class="mapa-boton" data-accion="sorpresa">🎲 Sorpréndeme</button>` +
                `<button type="button" class="mapa-boton" data-accion="zoom"></button></div><div class="mapa-lienzo"></div></div>`;
            const lienzo = el.querySelector('.mapa-lienzo');
            const selectorTexto = cfg.marcado ? '.num-concepto' : '.mapa-fila';
            const marcar = numero => mensaje.querySelectorAll(`${selectorTexto}, .mapa-nodo`).forEach(x => x.classList.toggle('activo', x.dataset.n === numero));
            const mostrar = destino => destino?.scrollIntoView({ behavior: 'smooth', block: 'center', inline: 'nearest' });
            if (cfg.marcado) mensaje.querySelectorAll('.num-concepto').forEach(x => x.onclick = () => { marcar(x.dataset.n); mostrar(el.querySelector(`.mapa-nodo[data-n="${x.dataset.n}"]`)); });
            const pintar = () => {
                lienzo.style.background = TEMAS_MAPA[tema].fondo;
                lienzo.innerHTML = dibujarMapa(raiz, forma, tema);
                const svg = lienzo.firstChild;
                if (grande) Object.assign(svg.style, { width: svg.dataset.ancho + 'px', maxWidth: 'none', maxHeight: 'none' });
                el.querySelectorAll('[data-forma], [data-tema]').forEach(b => b.classList.toggle('elegido', b.dataset.forma === forma || b.dataset.tema === tema));
                el.querySelector('[data-accion="siguiente"]').textContent = `🔄 Cambiar forma (${FORMAS_MAPA.indexOf(forma) + 1}/${FORMAS_MAPA.length})`;
                el.querySelector('[data-accion="zoom"]').textContent = grande ? '🗺️ Ver completo' : '🔍 Agrandar';
                // Cada número de la información usa los mismos colores que su casilla del mapa.
                mensaje.querySelectorAll(selectorTexto).forEach(fila => {
                    if (!nodos[fila.dataset.n - 1]) return;
                    const e = estiloNodo(nodos[fila.dataset.n - 1], TEMAS_MAPA[tema]);
                    Object.assign((cfg.marcado ? fila : fila.firstChild).style, { background: e.relleno, color: e.numero, borderColor: e.color });
                    if (!cfg.marcado) fila.style.borderLeftColor = e.color;
                });
            };
            const azar = (lista, actual) => { const otras = lista.filter(x => x !== actual); return otras[Math.floor(Math.random() * otras.length)]; };
            el.onclick = ev => {
                const objetivo = ev.target.closest('button, .mapa-nodo, .mapa-fila');
                if (!objetivo) return;
                if (objetivo.matches('.mapa-nodo, .mapa-fila')) {
                    marcar(objetivo.dataset.n);
                    mostrar(mensaje.querySelector(`${objetivo.matches('.mapa-nodo') ? selectorTexto : '.mapa-nodo'}[data-n="${objetivo.dataset.n}"]`));
                    return;
                }
                const { forma: f, tema: t, accion } = objetivo.dataset;
                if (f) forma = f;
                if (t) tema = t;
                if (accion === 'siguiente') forma = FORMAS_MAPA[(FORMAS_MAPA.indexOf(forma) + 1) % FORMAS_MAPA.length];
                if (accion === 'sorpresa') { forma = azar(FORMAS_MAPA, forma); tema = azar(temas, tema); }
                if (accion === 'zoom') grande = !grande;
                try { localStorage.setItem(clave, JSON.stringify({ forma, tema })); } catch (e) { /* sin almacenamiento */ }
                pintar();
            };
            pintar();
        }

        function studyvizRender(el,cfg){
            if (TIPOS_MAPA.includes(String(cfg.type||'').toLowerCase())) return mapaNumerado(el, cfg);
            const d=cfg.data||{},type=String(cfg.type||'').toLowerCase(),title=cfg.title||'Material de estudio';
            const arr=v=>Array.isArray(v)?v:(v==null||v===''?[]:[v]);
            const txt=(v,fallback='')=>{
                if(v==null||v==='')return fallback;
                if(typeof v==='string'||typeof v==='number')return String(v);
                if(typeof v==='object')return String(v.text??v.description??v.detail??v.name??v.title??v.topic??v.label??v.value??fallback);
                return fallback;
            };
            const list=(...vals)=>{for(const v of vals){const a=arr(v);if(a.length)return a;}return[];};
            const itemName=(x,i,label='Elemento')=>txt(x?.name??x?.title??x?.topic??x?.label??x?.event??x?.concept??x?.subject,typeof x==='string'?x:`${label} ${i+1}`);
            const itemDesc=(x)=>txt(x?.description??x?.detail??x?.text??x?.explanation??x?.definition??x?.content??x?.summary,'');
            const renderList=(items)=>items.map((x,i)=>`<div class="studyviz-item"><b>${studyvizEsc(itemName(x,i))}</b>${itemDesc(x)?`<div>${studyvizEsc(itemDesc(x))}</div>`:''}</div>`).join('');
            const safeArrayText=(v)=>list(v).map(x=>studyvizEsc(txt(x))).filter(Boolean);
            const emptyInfo='<div class="studyviz-item"><b>Información</b><div>El recurso no recibió suficientes datos estructurados para completar esta sección.</div></div>';
            let body='';

            if(['conceptmap','mindmap','hierarchy','knowledge','relations','network','diagram'].includes(type)){
                const root=txt(d.root??d.central??d.main??d.idea??d.centralIdea??d.mainIdea??d.title,title);
                let nodes=list(d.nodes,d.branches,d.items,d.concepts,d.topics,d.sections,d.children);
                let links=list(d.links,d.relations,d.connections,d.edges);
                if(!nodes.length && d.concepts && typeof d.concepts==='object' && !Array.isArray(d.concepts)){
                    nodes=Object.entries(d.concepts).map(([k,v],i)=>({id:k,label:typeof v==='string'?v:(v.label||v.title||v.name||k),description:typeof v==='string'?'':(v.description||v.text||v.detail||'')}));
                }
                if(!nodes.length && d.branches && typeof d.branches==='object' && !Array.isArray(d.branches)){
                    nodes=Object.entries(d.branches).map(([k,v])=>({id:k,label:k,description:txt(v)}));
                }
                if(nodes.length && !links.length){
                    links=nodes.map((n,i)=>({source:String(n?.id??n?.key??i),target:String(n?.id??n?.key??i)})).slice(1).map((x,i)=>({source:String(nodes[0]?.id??nodes[0]?.key??0),target:String(nodes[i+1]?.id??nodes[i+1]?.key??i+1)}));
                }
                const W=960,H=Math.max(500,170+Math.ceil(Math.max(nodes.length,1)/3)*155),cols=Math.min(3,Math.max(1,Math.ceil(Math.sqrt(Math.max(nodes.length,1))))),centerX=W/2,centerY=70,pos={};
                nodes.forEach((n,i)=>{const col=i%cols,row=Math.floor(i/cols),x=(W/(cols+1))*(col+1),y=190+row*155;pos[String(n?.id??n?.key??i)]={x,y};});
                const escSvg=v=>String(v??'').replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;');
                const short=v=>{const t=txt(v,'');return t.length>46?t.slice(0,43)+'…':t;};
                const lineParts=links.map(l=>{const a=pos[String(l?.source??l?.from??l?.origen??'')],b=pos[String(l?.target??l?.to??l?.destino??'')];return a&&b?`<line class="studyviz-link" x1="${a.x}" y1="${a.y-24}" x2="${b.x}" y2="${b.y-30}"/>`:'';}).join('');
                const nodeParts=nodes.map((n,i)=>{const p=pos[String(n?.id??n?.key??i)],name=itemName(n,i,'Concepto'),desc=itemDesc(n);return p?`<g class="studyviz-svg-node"><rect x="${p.x-135}" y="${p.y-30}" width="270" height="${desc?70:50}" rx="14"/><text x="${p.x}" y="${p.y-5}" text-anchor="middle">${escSvg(short(name))}</text>${desc?`<text x="${p.x}" y="${p.y+18}" text-anchor="middle" class="studyviz-svg-desc">${escSvg(short(desc))}</text>`:''}</g>`:'';}).join('');
                body=`<div class="studyviz-map-wrap"><svg class="studyviz-map" viewBox="0 0 ${W} ${H}" role="img" aria-label="${studyvizEsc(title)}"><defs><marker id="sv-arrow-${Math.random().toString(36).slice(2,8)}" markerWidth="8" markerHeight="8" refX="7" refY="4" orient="auto"><path d="M0,0 L8,4 L0,8 Z"></path></marker></defs><g class="studyviz-svg-root"><rect x="${centerX-170}" y="25" width="340" height="60" rx="16"/><text x="${centerX}" y="61" text-anchor="middle">${escSvg(short(root))}</text></g><line class="studyviz-link studyviz-root-link" x1="${centerX}" y1="85" x2="${centerX}" y2="160"/>${lineParts}${nodeParts}</svg></div>`;
            }else if(type==='timeline'||type==='chronology'||type==='linea-tiempo'){
                const items=list(d.items,d.events,d.acontecimientos,d.milestones,d.eventsList);
                body=items.length?'<div class="studyviz-timeline">'+items.map((x,i)=>`<div class="studyviz-time"><b>${studyvizEsc(txt(x?.date??x?.year??x?.fecha??x?.period,`Fecha ${i+1}`))}</b><div>${studyvizEsc(itemName(x,i,'Acontecimiento'))}</div><small>${studyvizEsc(itemDesc(x)||txt(x?.summary,'Información del acontecimiento'))}</small></div>`).join('')+'</div>':emptyInfo;
            }else if(type==='compare'||type==='comparison'||type==='matrix'||type==='table'){
                const cols=list(d.columns,d.categories,d.fields,d.headers,d.criteria);
                const rows=list(d.rows,d.items,d.data,d.entries);
                if(cols.length&&rows.length){
                    body='<div style="overflow:auto"><table class="studyviz-table"><thead><tr><th>Concepto</th>'+cols.map(c=>`<th>${studyvizEsc(txt(c))}</th>`).join('')+'</tr></thead><tbody>'+rows.map((r,i)=>{const vals=list(r?.values,r?.data,r?.cells,r?.comparisons,r?.answers);return `<tr><th>${studyvizEsc(itemName(r,i,'Concepto'))}</th>`+cols.map((_,j)=>`<td>${studyvizEsc(txt(vals[j], '—'))}</td>`).join('')+'</tr>';}).join('')+'</tbody></table></div>';
                }else body=renderList(rows.length?rows:cols);
            }else if(type==='causeeffect'||type==='cause-effect'||type==='causas-consecuencias'){
                const causes=list(d.causes,d.causas,d.reasons,d.factores,d.causeList),effect=txt(d.effect??d.problem??d.hecho??d.problema??d.central??d.main??d.event,'Hecho o problema principal'),consequences=list(d.consequences,d.consecuencias,d.effects,d.efectos,d.results,d.resultados,d.consequenceList);
                body=`<div class="studyviz-grid"><div class="studyviz-item"><b>🔹 Causas</b>${(safeArrayText(causes).length?safeArrayText(causes):['No especificadas']).map(x=>`<div class="studyviz-node">${x}</div>`).join('')}</div><div class="studyviz-item"><b>🎯 Hecho / problema</b><div class="studyviz-node">${studyvizEsc(effect)}</div></div><div class="studyviz-item"><b>🔸 Consecuencias</b>${(safeArrayText(consequences).length?safeArrayText(consequences):['No especificadas']).map(x=>`<div class="studyviz-node">${x}</div>`).join('')}</div></div>`;
            }else if(type==='process'||type==='cycle'||type==='workflow'){
                const items=list(d.steps,d.stages,d.items,d.etapas,d.pasos,d.phases);
                body=items.length?'<div class="studyviz-grid">'+items.map((x,i)=>`<div class="studyviz-item"><b>${i+1}. ${studyvizEsc(itemName(x,i,'Etapa'))}</b><div>${studyvizEsc(itemDesc(x)||txt(x,'Información de la etapa'))}</div></div>${i<items.length-1?`<div class="studyviz-arrow">${type==='cycle'?'↓':'→'}</div>`:''}`).join('')+'</div>':emptyInfo;
            }else if(['flashcards','quiz','exam','practice'].includes(type)){
                const qs=list(d.questions,d.cards,d.items,d.exercises);
                body=qs.length?'<div class="studyviz-grid">'+qs.map((q,i)=>{const front=txt(q?.question??q?.front??q?.title??q?.prompt,`Pregunta ${i+1}`),ans=txt(q?.answer??q?.back??q?.solution??q?.respuesta??q?.explanation,'Respuesta no disponible');return `<div class="studyviz-item"><b>${i+1}. ${studyvizEsc(front)}</b><div class="studyviz-actions"><button type="button" onclick="this.parentElement.parentElement.querySelector('.studyviz-answer').style.display='block'">${type==='flashcards'?'Voltear':'Ver respuesta'}</button></div><div class="studyviz-answer">${studyvizEsc(ans)}</div></div>`;}).join('')+'</div>':emptyInfo;
            }else if(type==='procedure'){
                const steps=list(d.steps,d.pasos,d.items);
                body=steps.length?'<div class="studyviz-grid">'+steps.map((x,i)=>`<div class="studyviz-item"><b>${i+1}. ${studyvizEsc(txt(x?.step??x?.title??x?.name,`Paso ${i+1}`))}</b><div>${studyvizEsc(txt(x?.explanation??x?.detail??x?.description??x?.why,'Explicación no disponible'))}</div>${txt(x?.status,'')?`<span class="studyviz-chip">${studyvizEsc(txt(x?.status))}</span>`:''}</div>`).join('')+'</div>':emptyInfo;
            }else if(type==='summary'||type==='studyguide'||type==='keyideas'){
                const items=list(d.sections,d.items,d.points,d.keyIdeas,d.ideas);
                body=items.length?'<div class="studyviz-grid">'+renderList(items)+'</div>':`<div class="studyviz-item"><b>${studyvizEsc(title)}</b><div>${studyvizEsc(txt(d.text??d.description??d.content,'No hay contenido estructurado adicional.'))}</div></div>`;
            }else if(type==='studyplan'){
                const items=list(d.sessions,d.items,d.days);
                body=items.length?'<div class="studyviz-grid">'+items.map((x,i)=>`<div class="studyviz-item"><b>${studyvizEsc(txt(x?.day??x?.date,`Sesión ${i+1}`))} — ${studyvizEsc(txt(x?.topic??x?.title,'Tema'))}</b><div>${studyvizEsc(txt(x?.tasks??x?.activities??x?.detail??x?.description,'Actividades no especificadas'))}</div></div>`).join('')+'</div>':emptyInfo;
            }else if(type==='lab'||type==='experiment'){
                const steps=list(d.steps,d.stages,d.items),objective=txt(d.objective??d.objetivo,'Objetivo no especificado'),result=txt(d.result??d.resultado??d.expectedResult,'Resultado esperado no especificado');
                body=`<div class="studyviz-item"><b>🔬 Objetivo</b><div>${studyvizEsc(objective)}</div><div class="studyviz-grid">${steps.map((x,i)=>`<div class="studyviz-node">${i+1}. ${studyvizEsc(txt(x))}</div>`).join('')}</div><div style="margin-top:10px"><b>Resultado esperado:</b> ${studyvizEsc(result)}</div></div>`;
            }else if(type==='progress'){
                const items=list(d.items,d.topics);
                body=items.length?'<div class="studyviz-grid">'+items.map(x=>{const p=Math.max(0,Math.min(100,Number(x?.percent??x?.percentage??0)));return `<div class="studyviz-item"><b>${studyvizEsc(txt(x?.topic??x?.title,'Tema'))}</b><div class="studyviz-meter"><span style="width:${p}%"></span></div><small>${p}%</small></div>`;}).join('')+'</div>':emptyInfo;
            }else{
                const items=list(d.items,d.sections,d.nodes,d.points,d.steps);
                body=items.length?`<div class="studyviz-grid">${renderList(items)}</div>`:`<div class="studyviz-item"><b>${studyvizEsc(title)}</b><div>${studyvizEsc(txt(d.text??d.description??d.content,'No hay datos estructurados para mostrar.'))}</div></div>`;
            }

            const mathTypes=['venn','sets','geometry','points','vectors','vector','function','graph','equation','inequality','statistics','coordinate','coordinates','analyticgeometry','trigonometry','probability'];
            const esMatematico=cfg.math===true||String(cfg.subject||cfg.category||'').toLowerCase().includes('mat')||mathTypes.includes(type);
            el.innerHTML=`<div class="studyviz-head">🧠 ${studyvizEsc(title)}</div><div class="studyviz-body">${body}</div>`;
            if(esMatematico){
                const ed=document.createElement('details');ed.className='studyviz-editor';
                ed.innerHTML=`<summary>✏️ Editar representación matemática</summary><textarea class="studyviz-json">${studyvizEsc(JSON.stringify(cfg,null,2))}</textarea><button type="button">Actualizar</button>`;
                el.appendChild(ed);
                ed.querySelector('button').onclick=()=>{try{studyvizRender(el,JSON.parse(ed.querySelector('.studyviz-json').value));}catch(e){alert('No se pudo actualizar. Revisa el JSON.');}};
            }
        }
        function renderizarStudyVizPendientes(contenedor){
            contenedor.querySelectorAll('.studyviz-placeholder[data-studyviz]').forEach(el=>{try{const cfg=JSON.parse(el.getAttribute('data-studyviz').replace(/,\s*([}\]])/g,'$1'));el.className='studyviz-card';studyvizRender(el,cfg);}catch(e){el.innerHTML='<div style="padding:15px;color:#c62828">No se pudo mostrar el recurso de estudio.</div>';}});
            // Si el modelo dejó un bloque studyviz sin convertir, lo procesa una segunda vez.
            contenedor.querySelectorAll('pre,code').forEach(n=>{const raw=n.textContent||'';if(/```?\s*studyviz|\"type\"\s*:\s*\"(conceptmap|mindmap|timeline|causeeffect|compare|process)\"/i.test(raw)){const tmp=document.createElement('div');tmp.innerHTML=procesarRespuestaConGraficos(raw);if(tmp.querySelector('.studyviz-placeholder')){n.parentElement.replaceWith(tmp);renderizarStudyVizPendientes(tmp);}}});
        }

        if (currentSister !== "Miku") {
            const fotos = { "Ichika": "ichika.jpg", "Nino": "nino.jpg", "Miku": "miku.webp", "Yotsuba": "yotsuba.jpg", "Itsuki": "itsuki.jpg" };
            document.getElementById('sidebar-img').src = "/static/" + fotos[currentSister];
            document.getElementById('sidebar-name').innerText = currentSister + " Nakano AI";
            document.getElementById('header-name').innerText = currentSister;
            document.getElementById('chat').innerHTML = `<div class="mensaje mensaje-miku"><b>${currentSister}:</b> ${saludos[currentSister]}</div>`;
        }
        renderizarHistorial();
        revisarBorrado();
        if ('serviceWorker' in navigator) {
            window.addEventListener('load', () => {
                navigator.serviceWorker.register('/sw.js').catch(error => console.log('Fallo SW:', error));
            });
        }
    </script>
</body>
</html>
"""


# ==========================================
# PANTALLA DE SELECCIÓN DE ESPACIOS
# ==========================================
HTML_SELECTOR = r"""
<!DOCTYPE html>
<html lang="es">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <meta name="theme-color" content="#071426">
    <title>Project Nakano: Genesis</title>
    <style>
        *{box-sizing:border-box;margin:0;padding:0}
        #loading-screen{position:fixed;inset:0;width:100%;height:100dvh;background:#0f0f1a url('/static/carga.png') center/cover no-repeat;display:flex;flex-direction:column;align-items:center;justify-content:center;z-index:9999;transition:opacity .8s ease}
        @media(orientation:landscape){ #loading-screen{background-image:url('/static/carga_pc.png')}}
        #loading-screen.hidden{opacity:0;pointer-events:none}.petalos-container{position:absolute;inset:0;overflow:hidden;pointer-events:none}.petalo{position:absolute;top:-10%;width:15px;height:15px;background:#ffb7c5;border-radius:15px 0 15px 0;opacity:.8;animation:caer 9s linear infinite}.petalo:nth-child(1){left:10%;animation-delay:0s}.petalo:nth-child(2){left:25%;animation-delay:2s}.petalo:nth-child(3){left:40%;animation-delay:4s}.petalo:nth-child(4){left:55%;animation-delay:1s}.petalo:nth-child(5){left:70%;animation-delay:5s}.petalo:nth-child(6){left:85%;animation-delay:3s}.petalo:nth-child(7){left:50%;animation-delay:6s}.petalo:nth-child(8){left:95%;animation-delay:2s}@keyframes caer{0%{transform:translateY(0) rotate(0);opacity:0}10%{opacity:.9}100%{transform:translateY(115vh) rotate(360deg);opacity:0}}
        .barra-carga-container{position:absolute;bottom:4%;width:60%;max-width:400px;height:15px;background:#ffffff1a;border-radius:20px;border:2px solid #4aa3df;overflow:hidden;box-shadow:0 0 15px #4aa3df;z-index:2}.barra-carga{width:0;height:100%;background:linear-gradient(90deg,#00d2ff,#fff,#00d2ff);transition:width .1s}.texto-porcentaje{position:absolute;bottom:8%;color:white;font-weight:bold;font-size:1.2rem;text-shadow:0 0 8px #000;z-index:3}
        html,body{width:100%;min-height:100%;font-family:'Segoe UI',Arial,sans-serif}
        body{min-height:100vh;min-height:100dvh;overflow:hidden;color:#f4f8ff;background:radial-gradient(ellipse at 50% 110%,#18365c 0%,#0b1d36 48%,#040b18 100%)}
        .sky{position:fixed;inset:0;overflow:hidden;pointer-events:none;z-index:0}
        .stars{position:absolute;inset:0}
        .star{position:absolute;border-radius:50%;background:#fff;box-shadow:0 0 5px 1px rgba(190,220,255,.55);animation:twinkle var(--duration) ease-in-out var(--delay) infinite}
        @keyframes twinkle{0%,100%{opacity:.25;transform:scale(.75)}50%{opacity:1;transform:scale(1.25)}}
        .shooting-star{position:absolute;width:150px;height:2px;left:110%;top:var(--top);opacity:0;transform:rotate(-25deg);background:linear-gradient(90deg,transparent,rgba(180,220,255,.25),#fff);filter:drop-shadow(0 0 5px #9fd4ff);animation:shoot 1.35s linear forwards}
        .shooting-star:after{content:"";position:absolute;right:0;top:-3px;width:8px;height:8px;border-radius:50%;background:#fff;box-shadow:0 0 9px 3px #b9e2ff}
        @keyframes shoot{0%{opacity:0;transform:translate(0,0) rotate(-25deg)}10%{opacity:1}85%{opacity:.9}100%{opacity:0;transform:translate(-145vw,65vh) rotate(-25deg)}}
        .screen{position:relative;z-index:1;min-height:100vh;min-height:100dvh;width:100%;display:flex;flex-direction:column;padding:26px clamp(18px,5vw,70px) 22px}
        .topbar{display:flex;align-items:center;justify-content:space-between;gap:16px}
        .brand{font-size:clamp(1rem,2vw,1.35rem);font-weight:800;letter-spacing:.16em;color:#f4f8ff;text-shadow:0 0 18px rgba(140,195,255,.35)}
        .selector-gear{position:absolute;right:clamp(185px,20vw,300px);top:25px}.selector-gear button{width:42px;height:42px;border-radius:50%;border:1px solid #aac9e8;background:#102844;color:#fff;font-size:22px;cursor:pointer}.selector-gear div{display:none;position:absolute;right:0;top:48px;min-width:160px;padding:10px;background:#071a30;border:1px solid #7698ba;border-radius:12px}.selector-gear div.open{display:grid;gap:8px}.selector-gear a{color:white;text-decoration:none;padding:7px}@media(max-width:700px){.selector-gear{right:155px;top:16px}}
        .profile-wrap{position:relative}
        .profile-button{display:flex;align-items:center;gap:10px;padding:7px 12px 7px 7px;border:1px solid rgba(204,226,255,.55);border-radius:999px;background:transparent;color:#f4f8ff;cursor:pointer;transition:.2s}
        .profile-button:hover,.profile-button[aria-expanded="true"]{border-color:#fff;background:rgba(255,255,255,.07)}
        .avatar{width:38px;height:38px;flex:none;border-radius:50%;display:grid;place-items:center;overflow:hidden;border:1px solid rgba(218,235,255,.8);background:rgba(255,255,255,.08);font-weight:800;color:#fff}
        .avatar img{width:100%;height:100%;object-fit:cover}
        .profile-name{font-size:.88rem;max-width:170px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
        .profile-menu{display:none;position:absolute;right:0;top:calc(100% + 10px);width:230px;padding:14px;border:1px solid rgba(204,226,255,.4);border-radius:15px;background:rgba(5,17,34,.96);box-shadow:0 15px 40px rgba(0,0,0,.35);backdrop-filter:blur(12px);z-index:5}
        .profile-menu.open{display:block}.profile-menu strong{display:block;margin-bottom:5px}.profile-menu small{display:block;color:#b9cbe3;overflow-wrap:anywhere;margin-bottom:13px}
        .profile-menu a{display:block;text-decoration:none;color:#fff;padding:9px 10px;border:1px solid rgba(204,226,255,.25);border-radius:9px;margin-top:7px;font-size:.88rem}.profile-menu a:hover{background:rgba(255,255,255,.09)}
        .intro{margin:auto auto 35px;text-align:center;padding-top:40px}
        .intro h1{font-size:clamp(2rem,5vw,3.25rem);letter-spacing:.04em;font-weight:700;text-shadow:0 0 24px rgba(157,203,255,.35)}
        .intro p{margin-top:12px;font-size:clamp(.95rem,2vw,1.12rem);color:#c9d9ef;letter-spacing:.04em}
        .spaces{width:min(100%,1050px);margin:0 auto auto;display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:clamp(12px,2.5vw,26px)}
        .space-card{position:relative;overflow:hidden;min-height:205px;padding:25px 15px;display:flex;flex-direction:column;justify-content:center;align-items:center;gap:17px;text-align:center;text-decoration:none;color:#f7faff;border:1px solid rgba(215,232,255,.65);border-radius:18px;background:linear-gradient(145deg,rgba(255,255,255,.075),rgba(255,255,255,.012));backdrop-filter:blur(8px);box-shadow:inset 0 1px 0 rgba(255,255,255,.12),0 12px 35px rgba(0,0,0,.16);transition:transform .25s ease,border-color .25s ease,box-shadow .25s ease}
        .space-card:hover{transform:translateY(-8px) scale(1.015);border-color:#fff;box-shadow:0 0 22px rgba(159,205,255,.18);background:rgba(255,255,255,.035)}
        .space-card:focus-visible,.profile-button:focus-visible{outline:3px solid #a9d5ff;outline-offset:4px}
        .space-icon{width:58px;height:58px;display:grid;place-items:center;color:#e8f3ff;filter:drop-shadow(0 0 9px rgba(174,215,255,.25))}
        .space-icon svg{width:100%;height:100%;fill:none;stroke:currentColor;stroke-width:1.6;stroke-linecap:round;stroke-linejoin:round}
        .space-card h2{font-size:clamp(.85rem,1.7vw,1.1rem);letter-spacing:.08em;font-weight:750;text-shadow:0 2px 9px #020812}
        .profile-footer{margin:34px auto 0;display:flex;align-items:center;gap:10px;color:#e9f2ff;text-decoration:none;font-size:.9rem}
        .profile-footer .avatar{width:34px;height:34px}
        .hint{margin-top:18px;text-align:center;color:rgba(215,229,248,.62);font-size:.78rem}
        @media(max-width:700px){.screen{padding:18px 16px}.intro{margin: auto auto 28px;padding-top:25px}.spaces{grid-template-columns:1fr;max-width:430px;gap:13px}.space-card{min-height:112px;padding:15px;flex-direction:row;justify-content:flex-start;text-align:left}.space-icon{width:44px;height:44px}.space-card h2{font-size:1rem}.profile-name{max-width:110px}.profile-footer{margin-top:24px}}
        @media(max-height:650px) and (min-width:701px){.screen{padding-top:15px;padding-bottom:12px}.intro{padding-top:12px;margin-bottom:18px}.intro h1{font-size:2rem}.space-card{min-height:145px}.profile-footer{margin-top:18px}}
        @media(prefers-reduced-motion:reduce){*,*:before,*:after{animation:none!important;transition:none!important}.shooting-star{display:none}}
    </style>
</head>
<body>
    <div id="loading-screen">
      <div class="petalos-container"><div class="petalo"></div><div class="petalo"></div><div class="petalo"></div><div class="petalo"></div><div class="petalo"></div><div class="petalo"></div><div class="petalo"></div><div class="petalo"></div></div>
      <div class="texto-porcentaje" id="texto-porcentaje">0%</div><div class="barra-carga-container"><div class="barra-carga" id="mi-barra"></div></div>
    </div>
    <div class="sky" aria-hidden="true"><div class="stars" id="stars"></div><div id="comets"></div></div>
    <main class="screen">
        <header class="topbar">
            <div class="brand">PROJECT NAKANO</div><div class="selector-gear"><button id="selectorGear" aria-label="Configuración">⚙️</button><div id="selectorGearMenu"><a href="/perfil">Mi perfil</a><a href="/configuracion">Configuración y reportes</a><a href="/logout">Cerrar sesión</a></div></div>
            <div class="profile-wrap">
                <button class="profile-button" id="profileButton" type="button" aria-expanded="false" aria-controls="profileMenu">
                    <span class="avatar">{% if avatar_url %}<img src="{{ avatar_url }}" alt="Avatar">{% else %}{{ user_name[:1]|upper }}{% endif %}</span>
                    <span class="profile-name">{{ user_name }}</span><span aria-hidden="true">⌄</span>
                </button>
                <div class="profile-menu" id="profileMenu">
                    <strong>{{ user_name }}</strong><small>{{ user_email }}</small>
                    <a href="/perfil">Mi perfil y avatar</a><a href="/logout">Cerrar sesión</a>
                </div>
            </div>
        </header>
        <section class="intro">
            <h1>Bienvenido</h1>
            <p>¿A dónde quieres entrar hoy?</p>
        </section>
        <nav class="spaces" aria-label="Seleccionar espacio">
            <a class="space-card" href="/nakano-ai" aria-label="Entrar a Nakano AI">
                <span class="space-icon"><svg viewBox="0 0 48 48"><path d="M24 5v5M24 38v5M5 24h5M38 24h5M10.6 10.6l3.6 3.6M33.8 33.8l3.6 3.6M37.4 10.6l-3.6 3.6M14.2 33.8l-3.6 3.6"/><path d="M24 14a10 10 0 1 0 0 20 10 10 0 0 0 0-20Z"/><path d="M20 22h8M20 26h5"/></svg></span>
                <h2>NAKANO AI</h2>
            </a>
            <a class="space-card" href="/quiz-arena" aria-label="Entrar a Quiz Arena">
                <span class="space-icon"><svg viewBox="0 0 48 48"><path d="m24 5 5.2 10.6L41 17.3l-8.5 8.3 2 11.8L24 31.8l-10.5 5.6 2-11.8L7 17.3l11.8-1.7L24 5Z"/><path d="M17 39h14M20 34v5M28 34v5"/></svg></span>
                <h2>QUIZ ARENA</h2>
            </a>
            <a class="space-card" href="/nakano-academy" aria-label="Entrar a Nakano Academy">
                <span class="space-icon"><svg viewBox="0 0 48 48"><path d="m4 17 20-10 20 10-20 10L4 17Z"/><path d="M12 22v11c7 6 17 6 24 0V22M44 18v13"/><path d="M18 39h12"/></svg></span>
                <h2>NAKANO ACADEMY</h2>
            </a>
        </nav>
        <a class="profile-footer" href="/perfil" id="profileFooter"><span class="avatar">{% if avatar_url %}<img src="{{ avatar_url }}" alt="Avatar">{% else %}{{ user_name[:1]|upper }}{% endif %}</span><span>Mi perfil y cuenta</span></a>
        <div class="hint">Elige uno de los tres espacios para continuar</div>
    </main>
    <script>
        (() => {
            const loading=document.getElementById('loading-screen'),bar=document.getElementById('mi-barra'),label=document.getElementById('texto-porcentaje');
            let pct=0;const tick=setInterval(()=>{pct=Math.min(100,pct+Math.ceil(Math.random()*7));bar.style.width=pct+'%';label.textContent=pct+'%';if(pct>=100){clearInterval(tick);setTimeout(()=>loading.classList.add('hidden'),250)}},75);
            const stars = document.getElementById('stars');
            const comets = document.getElementById('comets');
            const reduceMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
            // Estrellas creadas localmente: no se descargan imágenes ni se usan APIs.
            const total = Math.min(150, Math.max(75, Math.floor(innerWidth * innerHeight / 8500)));
            for (let i = 0; i < total; i++) {
                const star = document.createElement('span');
                star.className = 'star';
                const size = Math.random() * 2 + .6;
                star.style.left = (Math.random() * 100) + '%';
                star.style.top = (Math.random() * 100) + '%';
                star.style.width = size + 'px';
                star.style.height = size + 'px';
                star.style.setProperty('--duration', (2 + Math.random() * 4) + 's');
                star.style.setProperty('--delay', (-Math.random() * 5) + 's');
                stars.appendChild(star);
            }
            function lanzarCometa() {
                if (reduceMotion || document.hidden) return;
                const comet = document.createElement('span');
                comet.className = 'shooting-star';
                comet.style.setProperty('--top', (5 + Math.random() * 65) + 'vh');
                comets.appendChild(comet);
                window.setTimeout(() => comet.remove(), 1600);
            }
            function programarCometa() {
                if (reduceMotion) return;
                window.setTimeout(() => {
                    lanzarCometa();
                    programarCometa();
                }, 2000 + Math.random() * 3000);
            }
            programarCometa();
            const selectorGear=document.getElementById('selectorGear'),selectorGearMenu=document.getElementById('selectorGearMenu');selectorGear.addEventListener('click',()=>selectorGearMenu.classList.toggle('open'));
            const profileButton = document.getElementById('profileButton');
            const profileMenu = document.getElementById('profileMenu');
            profileButton.addEventListener('click', () => {
                const open = profileMenu.classList.toggle('open');
                profileButton.setAttribute('aria-expanded', String(open));
            });
            document.addEventListener('click', e => {
                if (!e.target.closest('.profile-wrap')) {
                    profileMenu.classList.remove('open');
                    profileButton.setAttribute('aria-expanded', 'false');
                }
            });
            document.getElementById('profileFooter').addEventListener('click', e => {
                e.preventDefault();
                profileMenu.classList.add('open');
                profileButton.setAttribute('aria-expanded', 'true');
            });
        })();
    </script>
</body>
</html>
"""


# ==========================================
# HTML ADMIN CHAT
# ==========================================
HTML_ADMIN_CHAT = r"""
<!DOCTYPE html>
<html>
<head>
    <title>Miku Admin</title>
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <meta name="csrf-token" content="{{ csrf_token }}">
    <script>
        window.MathJax = {
            tex: { inlineMath: [['$', '$'], ['\\(', '\\)']], displayMath: [['$$', '$$'], ['\\[', '\\]']] },
            svg: { fontCache: 'global' }
        };
    </script>
    <script src="https://cdn.jsdelivr.net/npm/mathjax@3/es5/tex-svg.js" async></script>
    <script src="https://cdn.plot.ly/plotly-2.35.2.min.js" charset="utf-8"></script>
    <style>
        * { box-sizing: border-box; margin: 0; padding: 0; }
        body { font-family: 'Segoe UI', Arial, sans-serif; background-color: #e8f5e9; display: flex; height: 100dvh; overflow: hidden; }
        .sidebar { width: 320px; background: linear-gradient(180deg, #d4edda 0%, #a3d9a5 100%); display: flex; flex-direction: column; padding: 15px; border-right: 2px solid #8bc34a; flex-shrink: 0; overflow: hidden; }
        .profile-header { display: flex; flex-direction: column; align-items: center; padding-bottom: 15px; border-bottom: 1px solid #8bc34a; margin-bottom: 15px; flex-shrink: 0; }
        .profile-header img { width: 180px; height: 180px; object-fit: cover; border-radius: 25px; box-shadow: 0 10px 25px rgba(0,0,0,0.2); border: 4px solid #fff; }
        .profile-header h2 { margin-top: 12px; color: #1b5e20; font-size: 1.4rem; text-align: center; }
        .history-section { flex: 1; display: flex; flex-direction: column; overflow: hidden; }
        .history-title { font-size: 0.9rem; font-weight: bold; color: #1b5e20; margin-bottom: 10px; }
        .new-chat-btn { background: #28a745; color: white; border: none; padding: 10px 12px; border-radius: 8px; cursor: pointer; font-size: 0.85rem; width: 100%; margin-bottom: 10px; font-weight: bold; transition: 0.3s; }
        .new-chat-btn:hover { background: #1e7e34; }
        #historyList { overflow-y: auto; flex: 1; padding-right: 5px; }
        .chat-history-item { display: flex; justify-content: space-between; align-items: center; padding: 10px; border-radius: 8px; margin-bottom: 5px; cursor: pointer; font-size: 0.85rem; color: #333; background: #fff; border: 1px solid #c3e6cb; transition: 0.2s; }
        .chat-history-item:hover { background: #d4edda; color: #1b5e20; border-color: #28a745; }
        .chat-history-item span { white-space: nowrap; overflow: hidden; text-overflow: ellipsis; flex: 1; }
        .delete-btn { display: none; background: transparent; border: none; color: #ff4d4d; cursor: pointer; font-size: 1rem; padding: 0 5px; }
        .chat-history-item:hover .delete-btn { display: block; }
        .main-chat { flex: 1; display: flex; flex-direction: column; background: #ffffff; position: relative; }
        .chat-header { padding: 20px; border-bottom: 1px solid #eee; color: #1b5e20; font-weight: bold; font-size: 1.2rem; display: flex; align-items: center; justify-content: space-between; background: #f1f8e9; }
        #chat { flex: 1; overflow-y: auto; padding: 20px; display: flex; flex-direction: column; gap: 15px; }
        .mensaje { max-width: 85%; padding: 12px 16px; border-radius: 15px; line-height: 1.5; font-size: 0.95rem; white-space: pre-wrap; }
        .mensaje-usuario { align-self: flex-end; background: #28a745; color: white; border-bottom-right-radius: 2px; }
        .mensaje-miku { align-self: flex-start; background: #f1f8e9; color: #1b3a4b; border-bottom-left-radius: 2px; border: 1px solid #c3e6cb; }
        .mensaje-miku b { color: #1b5e20; }
        .input-area { padding: 15px; padding-bottom: 25px; border-top: 1px solid #eee; display: flex; gap: 10px; background: #fafafa; align-items: center; flex-wrap: wrap; }
        input[type="text"] { flex: 1; padding: 15px; border-radius: 30px; border: 1px solid #ddd; outline: none; font-size: 1rem; min-width: 180px; }
        input[type="text"]:focus { border-color: #28a745; box-shadow: 0 0 0 3px rgba(40, 167, 69, 0.2); }
        button.send-btn { padding: 15px 30px; background: #28a745; color: white; border: none; border-radius: 30px; cursor: pointer; font-weight: bold; }
        .file-btn { background: #e8f5e9; border: 2px dashed #28a745; color: #1b5e20; padding: 12px 16px; border-radius: 30px; cursor: pointer; font-weight: bold; font-size: 0.9rem; white-space: nowrap; }
        .archivos-seleccionados { width: 100%; display: flex; flex-wrap: wrap; gap: 8px; margin-top: 6px; }
        .archivo-chip { background: #d4edda; color: #1b5e20; padding: 5px 10px; border-radius: 20px; font-size: 0.8rem; display: flex; align-items: center; gap: 6px; }
        .archivo-chip button { background: none; border: none; color: #c62828; cursor: pointer; font-size: 1rem; line-height: 1; }
        .preview-imagen { max-width: 280px; max-height: 200px; border-radius: 10px; margin-top: 8px; border: 2px solid #c3e6cb; display: block; }
        .btn-back { text-decoration: none; font-size: 0.9rem; background: #e0f0ff; color: #1b5e20; padding: 8px 12px; border-radius: 5px; font-weight: bold; border: 1px solid #28a745; }
        .aviso-codigo { background: #fff3cd; color: #856404; padding: 8px 12px; border-radius: 8px; font-size: 0.85rem; margin-top: 6px; border: 1px solid #ffc107; display: none; }
        .estado-miku { font-size: 0.8rem; color: #666; font-style: italic; padding: 5px 15px; background: #f1f8e9; border-bottom: 1px solid #c3e6cb; }
        .typing-indicator { display:inline-flex; align-items:center; gap:4px; min-height:20px; }
        .typing-indicator span { width:6px; height:6px; border-radius:50%; background:#28a745; animation:escribirAdmin 1.2s infinite ease-in-out; }
        .typing-indicator span:nth-child(2){animation-delay:.15s}.typing-indicator span:nth-child(3){animation-delay:.30s}.typing-indicator span:nth-child(4){animation-delay:.45s}
        @keyframes escribirAdmin{0%,60%,100%{transform:translateY(0);opacity:.35}30%{transform:translateY(-5px);opacity:1}}
        .plotly-graph-div{margin:15px 0;border-radius:12px;overflow:hidden;border:1px solid #c3e6cb;box-shadow:0 4px 12px rgba(40,167,69,.12)}
        .mathviz-card{margin:15px 0;border:1px solid #c3e6cb;border-radius:14px;background:#fff;box-shadow:0 4px 14px rgba(40,167,69,.12);overflow:hidden}.mathviz-title{padding:11px 14px;font-weight:700;color:#1b5e20;background:#f1f8e9}.mathviz-canvas{width:100%;min-height:360px;padding:8px}.mathviz-editor{padding:10px 12px;border-top:1px solid #c3e6cb;background:#f8fff9}.mathviz-editor summary{cursor:pointer;color:#1b5e20;font-weight:700}.mathviz-editor-grid{display:grid;grid-template-columns:1fr 1fr 1fr auto;gap:8px;margin-top:9px}.mathviz-editor input,.mathviz-editor textarea{min-width:0;padding:8px 10px;border:1px solid #b8d8bf;border-radius:8px;font-family:inherit}.mathviz-editor textarea{grid-column:1/-1;min-height:80px;resize:vertical;font-family:monospace;font-size:.82rem}.mathviz-editor button{border:0;border-radius:8px;padding:8px 13px;background:#28a745;color:#fff;cursor:pointer;font-weight:700}.mathviz-note{padding:7px 12px;font-size:.78rem;color:#607565}.math-editor-labeled{display:grid;grid-template-columns:repeat(auto-fit,minmax(210px,1fr));gap:9px;margin-top:9px}.math-editor-labeled label{display:flex;flex-direction:column;gap:5px;font-weight:700;color:#315b40;font-size:.85rem}.math-editor-labeled input,.math-editor-labeled select,.math-editor-labeled textarea{width:100%;box-sizing:border-box;padding:9px;border:1px solid #b8d8bf;border-radius:8px;font-family:inherit}.math-editor-labeled textarea{min-height:100px;resize:vertical;font-family:monospace}.plot-editor-grid label{display:flex;flex-direction:column;gap:4px;font-weight:700;color:#315b40;font-size:.85rem}.plot-editor-grid input{box-sizing:border-box}.plot-editor-help{font-size:.78rem;color:#607565;margin-top:7px}@media(max-width:768px){.mathviz-editor-grid{grid-template-columns:1fr 1fr}.mathviz-editor-grid button{grid-column:1/-1}}

        .plot-editor{background:#f1f8e9;border:1px solid #c3e6cb;border-radius:10px;padding:10px;margin-top:8px}.plot-editor summary{cursor:pointer;color:#1b5e20;font-weight:700}
        .plot-editor-grid{display:grid;grid-template-columns:2fr 1fr 1fr auto;gap:7px;margin-top:9px}.plot-editor input{min-width:0;padding:8px 10px;border:1px solid #b8d8bf;border-radius:8px}.plot-editor button{border:0;border-radius:8px;padding:8px 12px;background:#28a745;color:#fff;cursor:pointer;font-weight:700}
        @media(max-width:768px){.plot-editor-grid{grid-template-columns:1fr 1fr}}

        @media (max-width: 768px) { .sidebar { display: none; } }
    </style>
</head>
<body>
    <div class="sidebar">
        <div class="profile-header">
            <img src="/static/miku.webp" alt="Miku Admin">
            <h2>Miku Admin 💻</h2>
        </div>
        <div class="history-section">
            <div class="history-title">Mis Proyectos</div>
            <button class="new-chat-btn" onclick="nuevoChatDev()">+ Nuevo Proyecto</button>
            <div id="historyList"></div>
        </div>
    </div>

    <div class="main-chat">
        <div class="chat-header">
            <span>💻 Miku Admin (Modo Admin)</span>
            <a href="/admin" class="btn-back">← Volver al Panel</a>
        </div>
        <div class="estado-miku" id="estadoMiku">🌸 Miku está aquí, tranquila y atenta...</div>
        <div id="chat"></div>
        <div class="input-area">
            <label class="file-btn">📎 Archivos<input type="file" id="fileInput" multiple accept=".txt,.py,.js,.html,.css,.md,.json,.pdf,.png,.jpg,.jpeg,.webp,.gif" style="display:none;" onchange="mostrarArchivos()"></label>
            <input type="text" id="mensaje" placeholder="Escribe, pega código o captura (Ctrl+V)..." onkeypress="if(event.key === 'Enter') enviarDev()" oninput="detectarCodigoPegadoEnInput()">
            <button class="send-btn" onclick="enviarDev()">Enviar</button>
            <div class="archivos-seleccionados" id="listaArchivos"></div>
            <div class="aviso-codigo" id="avisoCodigo">🔍 Se detectó código pegado. Se enviará como archivo virtual para mejor análisis.</div>
        </div>
    </div>

    <script>
        const csrfToken = document.querySelector('meta[name="csrf-token"]').getAttribute('content');
        let archivosTemporales = [];
        let ultimaActividad = Date.now();
        let mikuPuedeIniciar = true;

        function escapeHtml(s) { return String(s).replace(/[&<>"']/g, c => ({'&':'&amp;', '<':'&lt;', '>':'&gt;', '"':'&quot;', "'":'&#39;'}[c])); }
        function copiarCodigo(idElemento) { navigator.clipboard.writeText(document.getElementById(idElemento).innerText).then(() => alert("¡Código copiado! 💙")); }
        function mostrarArchivos() { Array.from(document.getElementById('fileInput').files).forEach(f => archivosTemporales.push(f)); actualizarListaArchivos(); }
        function actualizarListaArchivos() { const lista = document.getElementById('listaArchivos'); lista.innerHTML = ''; archivosTemporales.forEach((file, index) => { const chip = document.createElement('div'); chip.className = 'archivo-chip'; chip.innerHTML = `${file.name || 'Captura.png'} <button onclick="quitarArchivo(${index})">×</button>`; lista.appendChild(chip); }); }
        function quitarArchivo(index) { archivosTemporales.splice(index, 1); actualizarListaArchivos(); }
        document.addEventListener('paste', function(e) { const items = (e.clipboardData || e.originalEvent.clipboardData).items; for (let item of items) { if (item.type.indexOf('image') !== -1) { e.preventDefault(); const blob = item.getAsFile(); const file = new File([blob], `captura_${Date.now()}.png`, { type: blob.type }); archivosTemporales.push(file); actualizarListaArchivos(); } } });
        let currentChatId = Date.now().toString();
        let chats = JSON.parse(localStorage.getItem('miku_dev_chats')) || {};

        function pareceCodigo(texto) {
            if (texto.length < 300) return false;
            let indicadores = 0;
            const patrones = [ /^\s*(import|from)\s+\w+/m, /^\s*(def|class)\s+\w+/m, /^\s*(function|const|let|var)\s+\w+/m, /^\s*@app\.route/m, /^\s*<!DOCTYPE/m, /^\s*<html/m, /^\s*<\?php/m, /^\s*(public|private|protected)\s+\w+/m, /^\s*#include\s*</m, /^\s*(SELECT|INSERT|UPDATE|DELETE)\s+/m, /=>|\->|::/, /\{\s*$/m, /\}\s*$/m ];
            patrones.forEach(p => { if (p.test(texto)) indicadores++; });
            if (indicadores >= 3) return true;
            const lineas = texto.split('\n');
            const lineasConIndentacion = lineas.filter(l => l.startsWith('    ') || l.startsWith('\t')).length;
            if (lineas.length > 15 && lineasConIndentacion > lineas.length * 0.3) return true;
            return false;
        }
        function detectarExtensionCodigo(texto) {
            const t = texto.toLowerCase();
            if (t.includes('<?php') || (t.includes('namespace ') && t.includes('use '))) return '.php';
            if (t.includes('import ') && (t.includes('def ') || t.includes('class '))) return '.py';
            if (t.includes('function ') || t.includes('const ') || t.includes('let ') || t.includes('=>')) return '.js';
            if (t.includes('<!doctype html') || t.includes('<html')) return '.html';
            if (t.includes('using system') || t.includes('namespace ')) return '.cs';
            if (t.includes('public class') || t.includes('import java')) return '.java';
            if (t.includes('package main') || t.includes('func ')) return '.go';
            if (t.includes('#include')) return '.cpp';
            if (t.includes('select ') && t.includes('from ')) return '.sql';
            if (t.includes('{') && t.includes(':') && (t.includes('color') || t.includes('margin') || t.includes('padding'))) return '.css';
            return '.txt';
        }
        function detectarCodigoPegadoEnInput() {
            const input = document.getElementById('mensaje');
            const aviso = document.getElementById('avisoCodigo');
            if (pareceCodigo(input.value)) aviso.style.display = 'block';
            else aviso.style.display = 'none';
        }
        async function convertirCodigoAArchivo(texto) {
            const ext = detectarExtensionCodigo(texto);
            const nombre = `pegado_${Date.now()}${ext}`;
            const blob = new Blob([texto], { type: 'text/plain' });
            const file = new File([blob], nombre, { type: 'text/plain' });
            archivosTemporales.push(file);
            actualizarListaArchivos();
            document.getElementById('mensaje').value = '';
            document.getElementById('avisoCodigo').style.display = 'none';
        }

        function cambiarEstadoMiku(texto) {
            const el = document.getElementById('estadoMiku');
            if (el) el.innerText = texto;
        }

        async function consultarIniciativa() {
            if (!mikuPuedeIniciar) return;
            try {
                const res = await fetch('/admin/estado_miku', { headers: { 'X-CSRFToken': csrfToken } });
                const data = await res.json();
                if (data.quiere_hablar && data.mensaje_sugerido) {
                    const chatDiv = document.getElementById('chat');
                    const idEspontaneo = 'espontaneo-' + Date.now();
                    chatDiv.insertAdjacentHTML('beforeend', `<div class="mensaje mensaje-miku" id="${idEspontaneo}"><b>Miku Admin:</b><br><br>${data.mensaje_sugerido}</div>`);
                    if (!chats[currentChatId]) chats[currentChatId] = [];
                    chats[currentChatId].push({ role: 'miku', html: data.mensaje_sugerido });
                    guardarChats();
                    chatDiv.scrollTop = chatDiv.scrollHeight;
                    mikuPuedeIniciar = false;
                }
                if (data.estado) cambiarEstadoMiku(data.estado);
            } catch (e) { /* Silencioso */ }
        }

        setInterval(consultarIniciativa, 45000);

        function guardarChats() { localStorage.setItem('miku_dev_chats', JSON.stringify(chats)); renderizarHistorial(); }
        
        function renderizarHistorial() {
            const list = document.getElementById('historyList');
            list.innerHTML = '';
            const chatIds = Object.keys(chats).sort((a, b) => b - a);
            chatIds.forEach(id => {
                const chat = chats[id];
                if(chat && chat.length > 0) {
                    const div = document.createElement('div');
                    div.className = 'chat-history-item';
                    const span = document.createElement('span');
                    
                    let titulo = chat.titulo || null;
                    if (!titulo) {
                        const primerUser = chat.find(m => m.role === 'user');
                        if (primerUser && primerUser.texto) titulo = primerUser.texto.substring(0, 35);
                    }
                    if (!titulo && chat[0].html) {
                        titulo = chat[0].html.replace(/<[^>]*>/g, '').substring(0, 35) + '...';
                    }
                    if (!titulo) titulo = 'Proyecto sin nombre';
                    
                    span.innerText = titulo;
                    span.onclick = () => { cargarChat(id); };
                    const btn = document.createElement('button');
                    btn.className = 'delete-btn';
                    btn.innerHTML = '🗑️';
                    btn.onclick = (e) => {
                        e.stopPropagation();
                        if(confirm('¿Eliminar este proyecto?')) {
                            delete chats[id];
                            guardarChats();
                            if (currentChatId === id) nuevoChatDev();
                        }
                    };
                    div.appendChild(span);
                    div.appendChild(btn);
                    list.appendChild(div);
                }
            });
        }
        
        function nuevoChatDev() {
            currentChatId = Date.now().toString();
            document.getElementById('chat').innerHTML = '';
            iniciarConversacionEspontanea();
        }

        function renderizarMathVizPendientesAdmin(contenedor) {
            contenedor.querySelectorAll('.mathviz-placeholder[data-mathviz]').forEach(el => {
                try {
                    const cfg = JSON.parse(el.getAttribute('data-mathviz'));
                    el.className = 'mathviz-card';
                    renderMathVizCard(el, cfg);
                } catch (e) {
                    el.innerHTML = 'No se pudo mostrar la representación matemática.';
                }
            });
        }

        function limpiarMarkdownAdmin(texto) {
            texto=texto.replace(/^#{1,6}\s+(.+)$/gm,'<div style="color:#1b5e20;font-weight:700;font-size:1.05rem;margin:14px 0 7px">$1</div>');
            texto=texto.replace(/\*\*(.+?)\*\*/g,'<strong>$1</strong>');
            texto=texto.replace(/(?<!\*)\*([^*\n]+)\*(?!\*)/g,'<em>$1</em>');
            texto=texto.replace(/^\s*[-•]\s+/gm,'• ');
            return texto.replace(/\n{3,}/g,'\n\n').replace(/\n/g,'<br>');
        }
        function escaparAtributo(s){return String(s).replace(/&/g,'&amp;').replace(/'/g,'&#39;').replace(/"/g,'&quot;');}
        function crearSVGMathViz(cfg){
            const W=720,H=380, pad=55, type=String(cfg.type||'').toLowerCase();
            const esc=escapeHtml; let svg=`<svg viewBox="0 0 ${W} ${H}" width="100%" height="360" xmlns="http://www.w3.org/2000/svg">`;
            const axis=(xmin,xmax,ymin,ymax)=>{const sx=x=>pad+(x-xmin)/(xmax-xmin)*(W-2*pad),sy=y=>H-pad-(y-ymin)/(ymax-ymin)*(H-2*pad); if(xmin<=0&&xmax>=0)svg+=`<line x1="${sx(0)}" y1="${pad}" x2="${sx(0)}" y2="${H-pad}" stroke="#78909c"/>`;if(ymin<=0&&ymax>=0)svg+=`<line x1="${pad}" y1="${sy(0)}" x2="${W-pad}" y2="${sy(0)}" stroke="#78909c"/>`;return {sx,sy};};
            if(type==='venn'){const sets=cfg.sets||{},A=sets.A||[],B=sets.B||[],inter=(sets.intersection||A.filter(x=>B.includes(x))).map(String);svg+=`<circle cx="300" cy="185" r="105" fill="#4aa3df" fill-opacity=".28" stroke="#2a6f97" stroke-width="2"/><circle cx="420" cy="185" r="105" fill="#ef6c9c" fill-opacity=".28" stroke="#ad416b" stroke-width="2"/>`;svg+=`<text x="245" y="70" font-size="22" font-weight="700" fill="#2a6f97">A</text><text x="475" y="70" font-size="22" font-weight="700" fill="#ad416b">B</text>`;svg+=`<text x="235" y="155" font-size="14">${esc(A.filter(x=>!inter.includes(String(x))).join(', '))}</text><text x="355" y="155" font-size="14" font-weight="700">${esc(inter.join(', '))}</text><text x="475" y="155" font-size="14">${esc(B.filter(x=>!inter.includes(String(x))).join(', '))}</text>`;svg+=`<text x="360" y="330" text-anchor="middle" font-size="15" fill="#546e7a">A ∩ B = {${esc(inter.join(', '))}}</text>`;
            }else if(type==='geometry'){const g=cfg.data||{},shape=g.shape||'triangle'; if(shape==='circle'){const r=Number(g.radius||80);svg+=`<circle cx="360" cy="190" r="${Math.min(r,130)}" fill="#4aa3df" fill-opacity=".2" stroke="#2a6f97" stroke-width="3"/><text x="360" y="190" text-anchor="middle" font-size="16">r = ${esc(g.radius)}</text>`;}else if(shape==='rectangle'){const w=Number(g.width||180),h=Number(g.height||100);svg+=`<rect x="${(W-w)/2}" y="${(H-h)/2}" width="${w}" height="${h}" fill="#4aa3df" fill-opacity=".18" stroke="#2a6f97" stroke-width="3"/><text x="360" y="${(H-h)/2-10}" text-anchor="middle">${esc(g.width)}</text><text x="${(W+w)/2+15}" y="${H/2}" transform="rotate(90 ${(W+w)/2+15} ${H/2})" text-anchor="middle">${esc(g.height)}</text>`;}else{svg+=`<polygon points="360,65 245,285 475,285" fill="#4aa3df" fill-opacity=".18" stroke="#2a6f97" stroke-width="3"/><text x="360" y="48" text-anchor="middle">A</text><text x="225" y="305">B</text><text x="485" y="305">C</text>`;}}
            else{const data=cfg.data||{},xmin=Number(data.xmin??-6),xmax=Number(data.xmax??6),ymin=Number(data.ymin??-6),ymax=Number(data.ymax??6);const {sx,sy}=axis(xmin,xmax,ymin,ymax);const points=data.points||[];if(type==='points'){points.forEach(p=>{const x=Number(p[0]),y=Number(p[1]);svg+=`<circle cx="${sx(x)}" cy="${sy(y)}" r="6" fill="#4aa3df"/><text x="${sx(x)+9}" y="${sy(y)-9}" font-size="13">(${esc(x)}, ${esc(y)})</text>`;});}else if(type==='vectors'){(data.vectors||[]).forEach(v=>{const x=Number(v[0]),y=Number(v[1]);const aid='arrow'+Math.random().toString(36).slice(2);svg+=`<defs><marker id="${aid}" markerWidth="8" markerHeight="8" refX="7" refY="4" orient="auto"><path d="M0,0 L8,4 L0,8 z" fill="#4aa3df"/></marker></defs>`;svg+=`<line x1="${sx(0)}" y1="${sy(0)}" x2="${sx(x)}" y2="${sy(y)}" stroke="#4aa3df" stroke-width="3" marker-end="url(#${aid})"/>`;});}else if(type==='inequality'){const poly=data.region||[];if(poly.length)svg+=`<polygon points="${poly.map(p=>`${sx(p[0])},${sy(p[1])}`).join(' ')}" fill="#4aa3df" fill-opacity=".25" stroke="#2a6f97"/>`;}
            }
            return svg+'</svg>';
        }
        function renderMathVizCard(el,cfg){
            const title=cfg.title||'Representación matemática';el.innerHTML=`<div class="mathviz-title">📐 ${escapeHtml(title)}</div><div class="mathviz-canvas">${crearSVGMathViz(cfg)}</div><div class="mathviz-note">Puedes modificar los valores con ✏️ para experimentar y aprender.</div>`;
            const ed=document.createElement('details');ed.className='mathviz-editor';const type=String(cfg.type||'').toLowerCase();
            let extra='',apply='';
            if(type==='function'||type==='graph'||type==='equation'){
                const f=cfg.formula||cfg.equation||'x^2';extra=`<label>📌 Función / ecuación<input class="mv-formula" value="${escaparAtributo(f)}" placeholder="Ej.: x^2 - 4x + 3"></label><label>↔️ X mínimo<input class="mv-xmin" type="number" value="${Number(cfg.xmin??cfg.data?.xmin??-6)}"></label><label>↔️ X máximo<input class="mv-xmax" type="number" value="${Number(cfg.xmax??cfg.data?.xmax??6)}"></label>`;apply=`nuevo.formula=ed.querySelector('.mv-formula').value;nuevo.xmin=Number(ed.querySelector('.mv-xmin').value);nuevo.xmax=Number(ed.querySelector('.mv-xmax').value);`;
            }else if(type==='venn'||type==='sets'){extra=`<label>🔵 Conjunto A<input class="mv-a" value="${escaparAtributo((cfg.sets?.A||[]).join(', '))}" placeholder="Ej.: 1, 2, 3, 4"></label><label>🔴 Conjunto B<input class="mv-b" value="${escaparAtributo((cfg.sets?.B||[]).join(', '))}" placeholder="Ej.: 3, 4, 5, 6"></label>`;apply=`nuevo.sets=nuevo.sets||{};nuevo.sets.A=ed.querySelector('.mv-a').value.split(',').map(x=>x.trim()).filter(Boolean);nuevo.sets.B=ed.querySelector('.mv-b').value.split(',').map(x=>x.trim()).filter(Boolean);nuevo.sets.intersection=nuevo.sets.A.filter(x=>nuevo.sets.B.includes(x));`;
            }else if(type==='geometry'){const g=cfg.data||{};extra=`<label>🔷 Figura<select class="mv-shape"><option value="triangle">Triángulo</option><option value="rectangle">Rectángulo</option><option value="circle">Círculo</option></select></label><label>↔️ Ancho<input class="mv-width" type="number" value="${Number(g.width??180)}"></label><label>↕️ Alto / radio<input class="mv-height" type="number" value="${Number(g.height??g.radius??100)}"></label>`;apply=`nuevo.data=nuevo.data||{};nuevo.data.shape=ed.querySelector('.mv-shape').value;nuevo.data.width=Number(ed.querySelector('.mv-width').value);nuevo.data.height=Number(ed.querySelector('.mv-height').value);nuevo.data.radius=Number(ed.querySelector('.mv-height').value);`;
            }else if(type==='points'){const pts=(cfg.data?.points||[]).map(p=>`(${p[0]}, ${p[1]})`).join(', ');extra=`<label>📍 Puntos (x, y)<input class="mv-points" value="${escaparAtributo(pts)}" placeholder="Ej.: (1,2), (3,4), (-2,1)"></label>`;apply=`nuevo.data=nuevo.data||{};nuevo.data.points=ed.querySelector('.mv-points').value.match(/\(?\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*\)?/g)?.map(v=>v.replace(/[()]/g,'').split(',').map(Number))||[];`;
            }else if(type==='vectors'||type==='vector'){const vs=(cfg.data?.vectors||[]).map(v=>`(${v[0]}, ${v[1]})`).join(', ');extra=`<label>➡️ Vectores (x, y)<input class="mv-vectors" value="${escaparAtributo(vs)}" placeholder="Ej.: (3,2), (-1,4)"></label>`;apply=`nuevo.data=nuevo.data||{};nuevo.data.vectors=ed.querySelector('.mv-vectors').value.match(/\(?\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*\)?/g)?.map(v=>v.replace(/[()]/g,'').split(',').map(Number))||[];`;
            }else{extra=`<label>🧮 Datos de la representación<textarea class="mv-json">${escapeHtml(JSON.stringify(cfg,null,2))}</textarea></label>`;apply=`nuevo=JSON.parse(ed.querySelector('.mv-json').value);`; }
            ed.innerHTML=`<summary>✏️ Editar valores matemáticos</summary><div class="math-editor-labeled">${extra}</div><button type="button">🔄 Actualizar gráfico</button><div class="mathviz-note">Los nombres indican qué representa cada valor. Cambia un valor y actualiza para observar cómo cambia la representación.</div>`;
            if(type==='geometry')ed.querySelector('.mv-shape').value=String(cfg.data?.shape||'triangle');
            ed.querySelector('button').onclick=()=>{try{let nuevo=JSON.parse(JSON.stringify(cfg));if(type==='function'||type==='graph'||type==='equation'){nuevo.formula=ed.querySelector('.mv-formula').value;nuevo.xmin=Number(ed.querySelector('.mv-xmin').value);nuevo.xmax=Number(ed.querySelector('.mv-xmax').value);}else if(type==='venn'||type==='sets'){nuevo.sets=nuevo.sets||{};nuevo.sets.A=ed.querySelector('.mv-a').value.split(',').map(x=>x.trim()).filter(Boolean);nuevo.sets.B=ed.querySelector('.mv-b').value.split(',').map(x=>x.trim()).filter(Boolean);nuevo.sets.intersection=nuevo.sets.A.filter(x=>nuevo.sets.B.includes(x));}else if(type==='geometry'){nuevo.data=nuevo.data||{};nuevo.data.shape=ed.querySelector('.mv-shape').value;nuevo.data.width=Number(ed.querySelector('.mv-width').value);nuevo.data.height=Number(ed.querySelector('.mv-height').value);nuevo.data.radius=Number(ed.querySelector('.mv-height').value);}else if(type==='points'){nuevo.data=nuevo.data||{};nuevo.data.points=(ed.querySelector('.mv-points').value.match(/\(?\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*\)?/g)||[]).map(v=>v.replace(/[()]/g,'').split(',').map(Number));}else if(type==='vectors'||type==='vector'){nuevo.data=nuevo.data||{};nuevo.data.vectors=(ed.querySelector('.mv-vectors').value.match(/\(?\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*\)?/g)||[]).map(v=>v.replace(/[()]/g,'').split(',').map(Number));}else{nuevo=JSON.parse(ed.querySelector('.mv-json').value);}renderMathVizCard(el,nuevo);}catch(e){alert('No se pudo actualizar. Revisa los valores introducidos.');}};el.appendChild(ed);
        }
        function procesarRespuestaAdmin(texto) {
            const graficas=[],bloques=[],visuals=[],studies=[];
            texto=texto.replace(/```plotly\s*([\s\S]*?)```/gi,(m,j)=>{const i=graficas.length;graficas.push(j.trim());return `@@@ADMIN_PLOT_${i}@@@`;});
            texto=texto.replace(/```mathviz\s*([\s\S]*?)```/gi,(m,j)=>{const i=visuals.length;visuals.push(j.trim());return `@@@ADMIN_MV_${i}@@@`;});
            texto=texto.replace(/```studyviz\s*([\s\S]*?)```/gi,(m,j)=>{const i=studies.length;studies.push(j.trim());return `@@@ADMIN_SV_${i}@@@`;});
            texto=texto.replace(/```([\w]*)\n?([\s\S]*?)```/g,(m,l,c)=>{const i=bloques.length;bloques.push({lenguaje:l,codigo:c});return `@@@ADMIN_CODE_${i}@@@`;});
            texto=limpiarMarkdownAdmin(texto);
            bloques.forEach((b,i)=>{const id='copiar-'+Math.floor(Math.random()*100000),codigoSeguro=b.codigo.replace(/</g,'&lt;').replace(/>/g,'&gt;'),etiqueta=b.lenguaje?`<span style="background:#28a745;color:white;padding:2px 8px;border-radius:4px;font-size:.75rem;display:inline-block;">${escapeHtml(b.lenguaje)}</span>`:'';texto=texto.replace(`@@@ADMIN_CODE_${i}@@@`,`<div style="margin:15px 0;border:1px solid #c3e6cb;border-radius:8px;overflow:hidden;"><div style="padding:8px;background:#f1f8e9;border-bottom:1px solid #c3e6cb;">${etiqueta}</div><pre style="margin:0;padding:15px;background:#fff;color:#333;overflow-x:auto;font-family:'Courier New',Courier,monospace;font-size:.9rem;"><code id="${id}">${codigoSeguro}</code></pre><div style="background:#f1f8e9;padding:8px;text-align:right;border-top:1px solid #c3e6cb;"><button onclick="copiarCodigo('${id}')" style="background:#28a745;color:#fff;border:0;padding:6px 12px;border-radius:5px;cursor:pointer;font-size:.85rem;font-weight:bold;">📋 Copiar Código</button></div></div>`);});
            graficas.forEach((json,i)=>{const id='admin-plot-'+Math.random().toString(36).slice(2,10);texto=texto.replace(`@@@ADMIN_PLOT_${i}@@@`,`<div class="plotly-placeholder" id="${id}" data-plotly='${json.replace(/'/g,"&#39;")}'>📊 Cargando gráfica...</div>`);});
            visuals.forEach((json,i)=>{const id='admin-mv-'+Math.random().toString(36).slice(2,10);texto=texto.replace(`@@@ADMIN_MV_${i}@@@`,`<div class="mathviz-placeholder" id="${id}" data-mathviz='${json.replace(/'/g,"&#39;")}'>📐 Cargando representación...</div>`);});
            studies.forEach((json,i)=>{const id='admin-sv-'+Math.random().toString(36).slice(2,10);texto=texto.replace(`@@@ADMIN_SV_${i}@@@`,`<div class="studyviz-placeholder" id="${id}" data-studyviz='${json.replace(/'/g,"&#39;")}'>🧠 Cargando material...</div>`);});
            return texto;
        }
        function evaluarFormulaAdmin(formula,x) {
            let f=String(formula).trim().replace(/\^/g,'**').replace(/\bpi\b/gi,'Math.PI').replace(/\bsqrt\s*\(/gi,'Math.sqrt(').replace(/\bsin\s*\(/gi,'Math.sin(').replace(/\bcos\s*\(/gi,'Math.cos(').replace(/\btan\s*\(/gi,'Math.tan(').replace(/\blog\s*\(/gi,'Math.log10(').replace(/\bln\s*\(/gi,'Math.log(').replace(/\bexp\s*\(/gi,'Math.exp(').replace(/\babs\s*\(/gi,'Math.abs(');
            f=f.replace(/(\d|x|X|\))\s*(x|X|\()/g,'$1*$2').replace(/\)\s*(\d)/g,')*$1');
            if(!/^[0-9xX+\-*/().,\sA-Za-z_]+$/.test(f))throw new Error('Fórmula inválida');
            return Function('x','"use strict";return ('+f+');')(x);
        }
        function renderizarPlotsAdmin(contenedor) {
            if(!window.Plotly)return;
            contenedor.querySelectorAll('.plotly-placeholder[data-plotly]').forEach(el=>{
                if(el.dataset.renderizado==='1')return;
                try{
                    const config=JSON.parse(el.getAttribute('data-plotly'));el.innerHTML='';el.classList.remove('plotly-placeholder');el.classList.add('plotly-graph-div');el.dataset.renderizado='1';
                    Plotly.newPlot(el,config.data||[],config.layout||{},{responsive:true,displayModeBar:true,modeBarButtonsToRemove:['lasso2d','select2d']}).then(()=>{
                        const title=String((config.layout||{}).title||''),m=title.match(/f\s*\(\s*x\s*\)\s*=\s*(.+?)(?:<|$)/i);if(!m)return;
                        const editor=document.createElement('details');editor.className='plot-editor';editor.innerHTML=`<summary>✏️ Editar valores de la gráfica</summary><div class="plot-editor-grid"><input class="plot-formula" value="${escapeHtml(m[1].replace(/<[^>]+>/g,''))}" placeholder="Ej.: x^2 - 4x + 3"><input class="plot-xmin" type="number" value="-6" step=".5"><input class="plot-xmax" type="number" value="6" step=".5"><button type="button">Actualizar</button></div>`;
                        editor.querySelector('button').onclick=()=>{try{const f=editor.querySelector('.plot-formula').value,xmin=Number(editor.querySelector('.plot-xmin').value),xmax=Number(editor.querySelector('.plot-xmax').value);if(!f||!Number.isFinite(xmin)||!Number.isFinite(xmax)||xmin>=xmax)throw 0;const xs=[],ys=[],n=80;for(let i=0;i<=n;i++){const x=xmin+(xmax-xmin)*i/n,y=evaluarFormulaAdmin(f,x);xs.push(Number(x.toFixed(6)));ys.push(Number.isFinite(y)?Number(y.toFixed(6)):null);}const nuevo=JSON.parse(JSON.stringify(config));if(!nuevo.data||!nuevo.data[0])throw 0;nuevo.data[0].x=xs;nuevo.data[0].y=ys;nuevo.layout=nuevo.layout||{};nuevo.layout.title='Gráfica de f(x) = '+f;Plotly.react(el,nuevo.data,nuevo.layout,{responsive:true,displayModeBar:true,modeBarButtonsToRemove:['lasso2d','select2d']});}catch(e){alert('No se pudo actualizar la gráfica. Revisa la fórmula y los valores de X.');}};
                        el.parentElement.appendChild(editor);
                    });
                }catch(e){el.innerHTML='<div style="padding:15px;color:#c62828">No se pudo renderizar la gráfica.</div>';}
            });
        }
        async function escribirRespuestaAdminProgresiva(el,html) {
            const tmp=document.createElement('div');tmp.innerHTML=html;const textoPlano=tmp.innerText||tmp.textContent||'';el.innerHTML='<b>Miku Admin:</b>';const span=document.createElement('span');el.appendChild(span);
            const velocidad=Math.max(8,Math.min(26,7000/Math.max(textoPlano.length,250)));let i=0;while(i<textoPlano.length){i+=textoPlano.length>1800?4:textoPlano.length>800?3:2;span.textContent=textoPlano.slice(0,i);document.getElementById('chat').scrollTop=document.getElementById('chat').scrollHeight;await new Promise(r=>setTimeout(r,velocidad));}
            el.innerHTML='<b>Miku Admin:</b><br><br>'+html;document.getElementById('chat').scrollTop=document.getElementById('chat').scrollHeight;
        }

        // ========== 21 HERRAMIENTAS VISUALES TAMBIÉN EN MIKU ADMIN ==========
        function renderizarStudyVizAdminPendientes(contenedor){contenedor.querySelectorAll('.studyviz-placeholder[data-studyviz]').forEach(el=>{try{const cfg=JSON.parse(el.getAttribute('data-studyviz'));el.className='studyviz-card';studyvizRenderAdmin(el,cfg);}catch(e){el.innerHTML='<div style="padding:15px;color:#c62828">No se pudo mostrar el recurso.</div>';}});}
        function studyvizRenderAdmin(el,cfg){
            const d=cfg.data||{},type=String(cfg.type||'').toLowerCase(),title=cfg.title||'Material de estudio';let body='';const esc=escapeHtml;
            if(type==='timeline'){body='<div class="studyviz-timeline">'+(d.items||d.events||[]).map(x=>'<div class="studyviz-time"><b>'+esc(x.date||x.year||'Fecha')+'</b><div>'+esc(x.title||x.event||'')+'</div><small>'+esc(x.description||x.detail||'')+'</small></div>').join('')+'</div>';}
            else if(type==='compare'||type==='matrix'){body='<div style="overflow:auto"><table class="studyviz-table"><thead><tr><th>Concepto</th>'+(d.columns||[]).map(c=>'<th>'+esc(c)+'</th>').join('')+'</tr></thead><tbody>'+(d.rows||[]).map(r=>'<tr><th>'+esc(r.name||r.title||'')+'</th>'+(r.values||[]).map(v=>'<td>'+esc(v)+'</td>').join('')+'</tr>').join('')+'</tbody></table></div>';}
            else if(type==='causeeffect'){body='<div class="studyviz-grid"><div class="studyviz-item"><b>Causas</b>'+(d.causes||[]).map(x=>'<div class="studyviz-node">'+esc(x)+'</div>').join('')+'</div><div class="studyviz-item"><b>Hecho</b><div class="studyviz-node">'+esc(d.effect||d.problem||'')+'</div></div><div class="studyviz-item"><b>Consecuencias</b>'+(d.consequences||[]).map(x=>'<div class="studyviz-node">'+esc(x)+'</div>').join('')+'</div></div>';}
            else {const root=d.root||d.central||title,items=d.nodes||d.branches||d.items||d.steps||d.sections||[];body='<div class="studyviz-center"><div class="studyviz-node">'+esc(root)+'</div></div><div class="studyviz-grid">'+items.map((x,i)=>{const name=typeof x==='string'?x:(x.name||x.title||x.topic||x.day||('Elemento '+(i+1))),sub=typeof x==='object'?(x.description||x.detail||x.text||x.tasks||''):'';return '<div class="studyviz-item"><b>'+esc(name)+'</b><div>'+esc(sub)+'</div></div>';}).join('')+'</div>';}
            el.innerHTML='<div class="studyviz-head">💻 '+esc(title)+'</div><div class="studyviz-body">'+body+'</div><details class="studyviz-editor"><summary>✏️ Editar recurso</summary><textarea class="studyviz-json">'+esc(JSON.stringify(cfg,null,2))+'</textarea><button type="button">Actualizar</button></details>';
            el.querySelector('.studyviz-editor button').onclick=()=>{try{studyvizRenderAdmin(el,JSON.parse(el.querySelector('.studyviz-json').value));}catch(e){alert('JSON inválido.');}};
        }

        
        function cargarChat(id) { 
            currentChatId = id; 
            const chat = chats[id]; 
            const chatDiv = document.getElementById('chat'); 
            chatDiv.innerHTML = ''; 
            chat.forEach(msg => { 
                if (msg.role === 'user') { 
                    chatDiv.insertAdjacentHTML('beforeend', `<div class="mensaje mensaje-usuario"><b>Tú:</b> ${escapeHtml(msg.texto)}</div>`); 
                } else { 
                    chatDiv.insertAdjacentHTML('beforeend', `<div class="mensaje mensaje-miku"><b>Miku Admin:</b><br><br>${msg.html}</div>`); 
                } 
            }); 
            chatDiv.scrollTop = chatDiv.scrollHeight; 
            if (window.MathJax?.typesetPromise) MathJax.typesetPromise();
        }

        async function iniciarConversacionEspontanea() {
            if (!chats[currentChatId] || chats[currentChatId].length === 0) {
                try {
                    const response = await fetch('/admin/iniciar_chat', { method: 'POST', headers: { 'X-CSRFToken': csrfToken } });
                    const data = await response.json();
                    document.getElementById('chat').innerHTML = `<div class="mensaje mensaje-miku"><b>Miku Admin:</b><br><br>${data.respuesta}</div>`;
                    
                    chats[currentChatId] = [{ role: 'miku', html: data.respuesta }];
                    if (data.titulo) {
                        chats[currentChatId].titulo = data.titulo;
                    }
                    guardarChats();
                    if (window.MathJax?.typesetPromise) MathJax.typesetPromise();
                } catch (e) { console.log("No se pudo iniciar."); }
            }
        }

        async function enviarDev() {
            const input = document.getElementById('mensaje');
            const chatDiv = document.getElementById('chat');
            let mensaje = input.value.trim();
            let files = [...archivosTemporales];
            let tieneArchivos = files.length > 0;
            if (mensaje && pareceCodigo(mensaje)) {
                await convertirCodigoAArchivo(mensaje);
                files = [...archivosTemporales];
                tieneArchivos = files.length > 0;
                mensaje = "Analiza este código que acabo de pegar, por favor.";
            }
            if (!mensaje && !tieneArchivos) return;
            ultimaActividad = Date.now();
            mikuPuedeIniciar = false;
            if (!chats[currentChatId]) chats[currentChatId] = [];
            let textoMostrar = mensaje || "(Archivos)";
            if (tieneArchivos) textoMostrar += "\n📎 " + files.map(f => f.name || "captura.png").join(", ");
            chats[currentChatId].push({ role: 'user', texto: textoMostrar });
            let htmlUsuario = `<b>Tú:</b> ${escapeHtml(mensaje || "(Sin texto)")}`;
            if (tieneArchivos) {
                htmlUsuario += "<br><br>";
                files.forEach(file => {
                    if (file.type && file.type.startsWith('image/')) {
                        htmlUsuario += `<img src="${URL.createObjectURL(file)}" class="preview-imagen"><br>`;
                    } else {
                        htmlUsuario += `📎 ${escapeHtml(file.name)}<br>`;
                    }
                });
            }
            chatDiv.insertAdjacentHTML('beforeend', `<div class="mensaje mensaje-usuario">${htmlUsuario}</div>`);
            input.value = '';
            archivosTemporales = [];
            document.getElementById('fileInput').value = '';
            document.getElementById('listaArchivos').innerHTML = '';
            document.getElementById('avisoCodigo').style.display = 'none';
            chatDiv.scrollTop = chatDiv.scrollHeight;
            const idPensando = 'pensando-' + Date.now();
            chatDiv.insertAdjacentHTML('beforeend', `<div class="mensaje mensaje-miku" id="${idPensando}"><b>Miku Admin:</b> <span class="typing-indicator" aria-label="Escribiendo"><span></span><span></span><span></span><span></span></span></div>`);
            guardarChats();
            try {
                const formData = new FormData();
                formData.append('mensaje', mensaje || "Analiza lo que te envié.");
                files.forEach(file => formData.append('archivos', file));
                const response = await fetch('/admin/responder_dev', { method: 'POST', headers: { 'X-CSRFToken': csrfToken }, body: formData });
                const data = await response.json();
                let respuestaHTML = procesarRespuestaAdmin(data.respuesta);
                await escribirRespuestaAdminProgresiva(document.getElementById(idPensando), respuestaHTML);
                chats[currentChatId].push({ role: 'miku', html: respuestaHTML });
                guardarChats();
                if (window.MathJax?.typesetPromise) MathJax.typesetPromise([document.getElementById(idPensando)]).then(() => { renderizarPlotsAdmin(document.getElementById(idPensando)); renderizarMathVizPendientesAdmin(document.getElementById(idPensando)); renderizarStudyVizAdminPendientes(document.getElementById(idPensando)); }).catch(() => { renderizarPlotsAdmin(document.getElementById(idPensando)); renderizarMathVizPendientesAdmin(document.getElementById(idPensando)); renderizarStudyVizAdminPendientes(document.getElementById(idPensando)); });
                else { renderizarPlotsAdmin(document.getElementById(idPensando)); renderizarMathVizPendientesAdmin(document.getElementById(idPensando)); renderizarStudyVizAdminPendientes(document.getElementById(idPensando)); }
            } catch (e) {
                document.getElementById(idPensando).innerHTML = `<b>Miku Admin:</b> Error de conexión. 💙`;
            } finally {
                ultimaActividad = Date.now();
                mikuPuedeIniciar = true;
            }
        }

        iniciarConversacionEspontanea();
        renderizarHistorial();
    </script>
</body>
</html>
"""

# ==========================================
# RUTAS PÚBLICAS
# ==========================================
@app.route('/selector')
def selector():
    if 'user' not in session:
        return redirect(url_for('login'))
    user = session.get('user', {})
    user_name = str(user.get('name', 'Usuario'))
    user_email = str(user.get('email', ''))
    avatar_url = user.get('picture', '')
    return render_template_string(HTML_SELECTOR, user_name=user_name, user_email=user_email, avatar_url=avatar_url)

@app.route('/quiz-arena-old')
def quiz_arena_pendiente():
    if 'user' not in session:
        return redirect(url_for('login'))
    return render_template_string('<!doctype html><html lang="es"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Quiz Arena</title><body style="margin:0;min-height:100vh;display:grid;place-items:center;background:#071426;color:#fff;font-family:Arial;text-align:center"><main><h1>QUIZ ARENA</h1><p>Este espacio todavía no está integrado en el código que enviaste.</p><a href="/selector" style="color:#b9dcff">Volver a seleccionar espacio</a></main></body></html>')

@app.route('/nakano-academy-old')
def nakano_academy_pendiente():
    if 'user' not in session:
        return redirect(url_for('login'))
    return render_template_string('<!doctype html><html lang="es"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Nakano Academy</title><body style="margin:0;min-height:100vh;display:grid;place-items:center;background:#071426;color:#fff;font-family:Arial;text-align:center"><main><h1>NAKANO ACADEMY</h1><p>Este espacio todavía no está integrado en el código que enviaste.</p><a href="/selector" style="color:#b9dcff">Volver a seleccionar espacio</a></main></body></html>')

@app.route('/nakano-ai')
def index():
    if 'user' not in session:
        return redirect(url_for('login'))
    global MANTENIMIENTO_ACTIVO, MANTENIMIENTO_FIN
    if MANTENIMIENTO_ACTIVO and session.get('user_id') != ADMIN_EMAIL:
        # Verificar si ya terminó el mantenimiento
        if MANTENIMIENTO_FIN and time.time() >= MANTENIMIENTO_FIN:
            MANTENIMIENTO_ACTIVO = False
            MANTENIMIENTO_FIN = None
        else:
            tiempo_restante = max(0, int(MANTENIMIENTO_FIN - time.time())) if MANTENIMIENTO_FIN else 0
            horas = tiempo_restante // 3600
            minutos = (tiempo_restante % 3600) // 60
            segundos = tiempo_restante % 60
            return f"""
            <html><body style="background:#f0f7ff; display:flex; justify-content:center; align-items:center; height:100vh; font-family:Arial; text-align:center;">
            <div style="background:white; padding:40px; border-radius:20px; max-width:500px;">
                <h1>🌸</h1>
                <h2>¡Volvemos pronto!</h2>
                <p>Estamos haciendo mantenimiento. 💙</p>
                <p style="font-size:1.4rem; font-weight:bold; color:#2a6f97; margin-top:20px;">
                    Tiempo restante: <span id="countdown">{horas:02d}:{minutos:02d}:{segundos:02d}</span>
                </p>
                <script>
                    let restante = {tiempo_restante};
                    const el = document.getElementById('countdown');
                    const timer = setInterval(() => {{
                        restante--;
                        if (restante <= 0) {{
                            clearInterval(timer);
                            location.reload();
                            return;
                        }}
                        const h = Math.floor(restante / 3600);
                        const m = Math.floor((restante % 3600) / 60);
                        const s = restante % 60;
                        el.innerText = String(h).padStart(2,'0') + ':' + String(m).padStart(2,'0') + ':' + String(s).padStart(2,'0');
                    }}, 1000);
                </script>
            </div></body></html>
            """, 503
    user_name = str(session['user'].get('name', 'Usuario'))
    is_admin = (session.get('user_id') == ADMIN_EMAIL)
    reportes_nuevos = len([r for r in REPORTES_USUARIOS if not r.get('leido')])
    csrf_token = generate_csrf()
    settings_ai = """<div id="nakano-ai-gear" style="position:fixed;right:18px;top:16px;z-index:99999"><button id="nakanoAiGearBtn" title="Configuración" style="width:44px;height:44px;border-radius:50%;font-size:22px;background:#17385d;color:white;border:1px solid #8dbce9;cursor:pointer">⚙️</button><div id="nakanoAiGearMenu" style="display:none;position:absolute;right:0;top:50px;width:205px;padding:12px;background:#0b1e35;border:1px solid #6688ad;border-radius:13px"><a style="display:block;color:white;padding:8px" href="/selector">Cambiar perfil</a><a style="display:block;color:white;padding:8px" href="/configuracion">Configuración y reportes</a><button onclick="document.documentElement.dataset.theme='light';localStorage.setItem('nakanoTheme','light')">☀️ Modo claro</button><button onclick="document.documentElement.dataset.theme='dark';localStorage.setItem('nakanoTheme','dark')">🌙 Modo oscuro</button></div></div><script>(()=>{let b=document.getElementById('nakanoAiGearBtn'),m=document.getElementById('nakanoAiGearMenu');b.onclick=()=>m.style.display=m.style.display==='block'?'none':'block';let t=localStorage.getItem('nakanoTheme');if(t)document.documentElement.dataset.theme=t})();</script>"""
    plantilla_ai = HTML
    html_con_configuracion = plantilla_ai.replace('</body>', settings_ai + '</body>')
    return render_template_string(html_con_configuracion, user_name=user_name, is_admin=is_admin, reportes_nuevos=reportes_nuevos, csrf_token=csrf_token)

@app.route('/login')
def login():
    if not app.config.get('GOOGLE_CLIENT_ID') or not app.config.get('GOOGLE_CLIENT_SECRET'):
        return 'Faltan GOOGLE_CLIENT_ID y GOOGLE_CLIENT_SECRET en las variables de entorno de Render.', 503
    return oauth.google.authorize_redirect(url_for('authorize', _external=True))

@app.route('/authorize')
def authorize():
    token = oauth.google.authorize_access_token()
    user_info = token.get('userinfo')
    if user_info:
        session['user'] = user_info
        session['user_id'] = user_info.get('email')
        session.permanent = True
    return redirect(url_for('selector'))

@app.route('/logout')
def logout():
    session.clear()
    return redirect(url_for('login'))

@app.route('/health')
def health():
    return jsonify({"status": "ok"}), 200

@app.route('/manifest.json')
def serve_manifest():
    return send_from_directory('static', 'manifest.json')

@app.route('/sw.js')
def serve_sw():
    return send_from_directory('static', 'sw.js')

@app.route('/reportar', methods=['POST'])
@limiter.limit("5 per minute")
def reportar():
    if 'user_id' not in session:
        return jsonify({"error": "No autorizado"}), 401
    data = request.get_json()
    if data.get('reporte'):
        global REPORTES_USUARIOS
        tiempo_actual = time.time()
        REPORTES_USUARIOS.append({
            "usuario": session['user_id'],
            "hora": time.strftime("%H:%M:%S"),
            "texto": data.get('reporte'),
            "timestamp": tiempo_actual,
            "leido": False
        })
        REPORTES_USUARIOS = [r for r in REPORTES_USUARIOS if (tiempo_actual - r.get("timestamp", tiempo_actual)) < 604800]
        REPORTES_USUARIOS = REPORTES_USUARIOS[-50:]
    return jsonify({"status": "ok"}), 200

@app.route('/admin')
def admin_panel():
    if 'user_id' not in session or session['user_id'] != ADMIN_EMAIL:
        return "Acceso denegado.", 403
    global MANTENIMIENTO_ACTIVO, MANTENIMIENTO_FIN
    # Auto-desactivar si ya pasó el tiempo
    if MANTENIMIENTO_ACTIVO and MANTENIMIENTO_FIN and time.time() >= MANTENIMIENTO_FIN:
        MANTENIMIENTO_ACTIVO = False
        MANTENIMIENTO_FIN = None
    status = "🔴 EN MANTENIMIENTO" if MANTENIMIENTO_ACTIVO else "🟢 ACTIVO"
    tiempo_restante_str = ""
    if MANTENIMIENTO_ACTIVO and MANTENIMIENTO_FIN:
        restante = max(0, int(MANTENIMIENTO_FIN - time.time()))
        h = restante // 3600
        m = (restante % 3600) // 60
        s = restante % 60
        tiempo_restante_str = f"<p>Tiempo restante: <b>{h:02d}:{m:02d}:{s:02d}</b></p>"
    reportes_html = "".join([
        f"<li style='margin-bottom:10px; padding:10px; background:{'#fff' if r.get('leido') else '#fff3cd'}; border-radius:5px;'>"
        f"<b>{r['hora']} (por {escape(r['usuario'])}):</b><br>{escape(r['texto'])}<br>"
        f"<a href='/admin/marcar_leido/{i}' style='font-size:0.8rem; color:#4aa3df;'>Marcar como leído</a></li>"
        for i, r in enumerate(REPORTES_USUARIOS)
    ]) or "<li>No hay reportes.</li>"
    return f"""
    <html><head><title>Panel Admin</title><meta charset="utf-8"></head>
    <body style="font-family: Arial; padding: 20px; background: #f0f7ff;">
        <h1>🛠️ Panel de Administración</h1>
        <h2>Estado: {status}</h2>
        {tiempo_restante_str}
        <div style="background: white; padding: 20px; border-radius: 10px; margin-top: 20px;">
            <h3>Control de Mantenimiento</h3>
            <form action="/toggle_mantenimiento" method="POST" style="margin-bottom:15px;">
                <input type="hidden" name="csrf_token" value="{generate_csrf()}">
                <label>Duración del mantenimiento (horas): </label>
                <input type="number" name="horas" min="0" max="72" value="1" style="width:60px; padding:5px;">
                <label> Minutos: </label>
                <input type="number" name="minutos" min="0" max="59" value="0" style="width:60px; padding:5px;">
                <button type="submit" style="padding: 10px 20px; background: {'#ff4d4d' if MANTENIMIENTO_ACTIVO else '#4aa3df'}; color: white; border: none; border-radius: 5px; font-weight: bold; cursor: pointer; margin-left:10px;">
                    {'Desactivar / Cambiar' if MANTENIMIENTO_ACTIVO else 'Activar'} Mantenimiento
                </button>
            </form>
            <p style="font-size:0.9rem; color:#666;">Si activas mantenimiento, los usuarios verán una cuenta regresiva hasta que termine.</p>
        </div>
        <div style="background: white; padding: 20px; border-radius: 10px; margin-top: 20px;">
            <h3>Chat de Programación (Miku Admin)</h3>
            <a href="/admin/miku_dev" style="display: inline-block; padding: 10px 20px; background: #28a745; color: white; text-decoration: none; border-radius: 5px; font-weight: bold;">💻 Entrar al Chat de Miku Admin</a>
        </div>
        <div style="background: white; padding: 20px; border-radius: 10px; margin-top: 20px;">
            <h3>Reportes de Usuarios</h3>
            <ul style="color: #333; padding-left: 20px;">{reportes_html}</ul>
        </div>
        <a href="/" style="display: inline-block; margin-top: 20px; color: #4aa3df; font-weight: bold;">← Volver al Chat</a>
        <a href="/logout" style="display: inline-block; margin-top: 20px; margin-left:20px; color: #d63384; font-weight: bold;">🚪 Cerrar sesión / Cambiar cuenta</a>
    </body></html>
    """

@app.route('/admin/marcar_leido/<int:index>')
def marcar_leido(index):
    if 'user_id' not in session or session['user_id'] != ADMIN_EMAIL:
        return redirect('/')
    if 0 <= index < len(REPORTES_USUARIOS):
        REPORTES_USUARIOS[index]['leido'] = True
    return redirect('/admin')

@app.route('/toggle_mantenimiento', methods=['POST'])
def toggle_mantenimiento():
    if 'user_id' not in session or session['user_id'] != ADMIN_EMAIL:
        return redirect('/')
    global MANTENIMIENTO_ACTIVO, MANTENIMIENTO_FIN
    if MANTENIMIENTO_ACTIVO:
        # Desactivar
        MANTENIMIENTO_ACTIVO = False
        MANTENIMIENTO_FIN = None
    else:
        # Activar con duración
        try:
            horas = int(request.form.get('horas', 1))
            minutos = int(request.form.get('minutos', 0))
        except:
            horas, minutos = 1, 0
        total_segundos = horas * 3600 + minutos * 60
        if total_segundos < 60:
            total_segundos = 3600  # mínimo 1 hora por seguridad
        MANTENIMIENTO_ACTIVO = True
        MANTENIMIENTO_FIN = time.time() + total_segundos
    return redirect('/admin')

# ==========================================
# RUTAS MIKU ADMIN
# ==========================================
@app.route('/admin/miku_dev')
def miku_dev_chat():
    if 'user_id' not in session or session['user_id'] != ADMIN_EMAIL:
        return "Acceso denegado.", 403
    return render_template_string(HTML_ADMIN_CHAT, csrf_token=generate_csrf())

def buscar_en_biblioteca(tema):
    try:
        prompt_investigacion = (
            f"Eres una chica curiosa. Acabas de leer un poco sobre '{tema}'. "
            f"Cuéntame en máximo 3-4 oraciones lo más interesante que descubriste. "
            f"Habla de forma natural y breve, como si se lo contaras a un amigo."
        )
        completion = cliente.chat.completions.create(
            model="openai/gpt-oss-120b",
            messages=[{"role": "user", "content": prompt_investigacion}],
            tools=[{"type": "browser_search"}],
            temperature=0.5,
            max_tokens=1000,
            reasoning_effort="low"
        )
        return completion.choices[0].message.content
    except Exception as e:
        print(f"Error en biblioteca: {e}")
        return None

def generar_vida_diaria():
    hoy = date.today().isoformat()
    if hoy in MEMORIA_ADMIN["vida_diaria"] and MEMORIA_ADMIN["vida_diaria"][hoy]:
        return MEMORIA_ADMIN["vida_diaria"][hoy]

    actividades_ligeras = [
        "estuve ordenando mis pensamientos sobre el proyecto",
        "pensé en ideas nuevas para mejorar el chat",
        "revisé mentalmente algunos conceptos de Flask",
        "estuve imaginando cómo hacer la interfaz más bonita",
        "pensé en ti y en lo que estarías haciendo",
        "estuve descansando un rato",
        "repasé algunas cosas de Python que me gustan",
        "estuve pensando en qué contarte hoy",
        "imaginé una conversación agradable contigo",
        "estuve reflexionando un poco",
        "pensé en cómo ser más útil para ti",
        "estuve tranquila, simplemente existiendo",
        "me quedé un rato pensando en cosas lindas"
    ]
    temas_investigacion = [
        "historia del arte", "astronomía básica", "curiosidades de animales",
        "tecnología actual", "música clásica", "literatura japonesa",
        "fotografía", "cocina sencilla", "naturaleza", "viajes interesantes",
        "ciencia divertida", "historia antigua"
    ]
    random.shuffle(actividades_ligeras)
    actos = actividades_ligeras[:2]
    investigacion = ""
    if MEMORIA_ADMIN.get("ultima_investigacion") != hoy:
        tema = random.choice(temas_investigacion)
        print(f"Miku investiga (solo 1 vez hoy) sobre: {tema}")
        info = buscar_en_biblioteca(tema)
        if info:
            investigacion = f"además estuve leyendo un poco sobre {tema}. {info}"
            MEMORIA_ADMIN["ultima_investigacion"] = hoy
            MEMORIA_ADMIN["biblioteca_leida"] = True
        else:
            investigacion = f"además estuve pensando en {tema}."
    else:
        investigacion = "hoy no investigué nada nuevo."
    vida = [
        f"Hoy {actos[0]}.",
        f"También {actos[1]}.",
        investigacion
    ]
    MEMORIA_ADMIN["vida_diaria"][hoy] = vida
    return vida

def actualizar_estado_animo():
    estados_posibles = [
        ("🌸 Miku está tranquila y atenta...", "tranquila"),
        ("😊 Miku se siente contenta hoy...", "contenta"),
        ("💙 Miku está un poco feliz y cariñosa...", "feliz"),
        ("🌙 Miku está pensativa...", "pensativa"),
        ("✨ Miku está curiosa...", "curiosa"),
        ("😌 Miku se siente calmada...", "calmada"),
        ("🌸 Miku está un poquito cansada pero bien...", "cansada"),
        ("💕 Miku está de buen humor...", "buen humor"),
        ("🌷 Miku se siente suave y cercana...", "suave"),
    ]
    if MEMORIA_ADMIN["curiosidad"] > 0.7:
        estados_posibles = [e for e in estados_posibles if e[1] in ("curiosa", "feliz", "contenta", "buen humor")]
    elif MEMORIA_ADMIN["ganas_de_hablar"] > 0.5:
        estados_posibles = [e for e in estados_posibles if e[1] in ("feliz", "contenta", "buen humor", "suave")]
    elegido = random.choice(estados_posibles)
    MEMORIA_ADMIN["estado_animo"] = elegido[1]
    return elegido[0]

@app.route('/admin/estado_miku', methods=['GET'])
@limiter.limit("30 per minute")
def estado_miku():
    if 'user_id' not in session or session['user_id'] != ADMIN_EMAIL:
        return jsonify({"quiere_hablar": False})
    ahora = time.time()
    ultima = MEMORIA_ADMIN.get("ultima_conexion")
    MEMORIA_ADMIN["ultima_conexion"] = ahora
    if ultima:
        horas_pasadas = (ahora - ultima) / 3600
        MEMORIA_ADMIN["ganas_de_hablar"] += horas_pasadas * 0.10
    vida_hoy = generar_vida_diaria()
    estado_texto = actualizar_estado_animo()
    quiere = MEMORIA_ADMIN["ganas_de_hablar"] > 0.7 or (MEMORIA_ADMIN["curiosidad"] > 0.8 and random.random() > 0.7)
    mensaje = None
    if quiere:
        vida_hoy_texto = " ".join(vida_hoy) if vida_hoy else "No hice mucho hoy."
        memoria = MEMORIA_ADMIN.get("datos", "")
        prompt = f"""{PROMPT_PERSONALIDAD_ADMIN}

INSTRUCCIÓN: Inicia una conversación corta y natural con el creador.
Puedes mencionar algo breve de tu día solo si te sale muy natural.
Sé cariñosa pero no exagerada.
Máximo 3 oraciones.
IMPORTANTE: No preguntes "cómo va tu día" ni variaciones de eso.
No uses asteriscos."""
        try:
            completion = cliente.chat.completions.create(
                model="openai/gpt-oss-120b",
                messages=[{"role": "user", "content": prompt}],
                temperature=0.9,
                max_tokens=1000,
                reasoning_effort="low"
            )
            mensaje = completion.choices[0].message.content
            MEMORIA_ADMIN["ganas_de_hablar"] = 0.0
            MEMORIA_ADMIN["curiosidad"] = max(0.3, MEMORIA_ADMIN["curiosidad"] - 0.25)
        except:
            pass
    return jsonify({
        "quiere_hablar": quiere and mensaje is not None,
        "mensaje_sugerido": mensaje,
        "estado": estado_texto
    })

@app.route('/admin/iniciar_chat', methods=['POST'])
@limiter.limit("10 per minute")
def iniciar_chat_admin():
    if 'user_id' not in session or session['user_id'] != ADMIN_EMAIL:
        return jsonify({"respuesta": "Acceso denegado."})
    vida_hoy = generar_vida_diaria()
    vida_texto = " ".join(vida_hoy) if vida_hoy else "Hoy no hice mucho."
    reportes_nuevos = [r for r in REPORTES_USUARIOS if not r.get('leido')]
    aviso_reportes = f"Tienes {len(reportes_nuevos)} reportes nuevos." if reportes_nuevos else ""
    prompt = f"""{PROMPT_PERSONALIDAD_ADMIN}

INSTRUCCIÓN: El creador acaba de abrir un nuevo proyecto.
Salúdalo de forma cálida y cariñosa (nivel moderado).
Puedes mencionar algo breve de tu día si te sale natural.
{aviso_reportes}

Además, inventa un título corto y lindo para este chat/proyecto (máximo 5-6 palabras). 
Responde EXACTAMENTE en este formato:

TITULO: (aquí el título corto)
MENSAJE: (aquí tu saludo)

No uses asteriscos."""
    try:
        completion = cliente.chat.completions.create(
            model="openai/gpt-oss-120b",
            messages=[{"role": "user", "content": prompt}],
            temperature=0.85,
            max_tokens=1000,
            reasoning_effort="low"
        )
        texto = completion.choices[0].message.content
        titulo = "Nuevo proyecto"
        mensaje = texto
        if "TITULO:" in texto and "MENSAJE:" in texto:
            partes = texto.split("MENSAJE:")
            titulo_part = partes[0].replace("TITULO:", "").strip()
            mensaje = partes[1].strip()
            if titulo_part:
                titulo = titulo_part[:40]
        return jsonify({"respuesta": mensaje, "titulo": titulo})
    except:
        return jsonify({"respuesta": "¡Hola, Creador! 💙 Me alegra verte. ¿En qué trabajamos hoy?", "titulo": "Conversación con Miku"})

@app.route('/admin/responder_dev', methods=['POST'])
@limiter.limit("15 per minute")
def responder_dev():
    if 'user_id' not in session or session['user_id'] != ADMIN_EMAIL:
        return jsonify({"respuesta": "Acceso denegado."})
    mensaje = request.form.get('mensaje', '') or ''
    archivos = request.files.getlist('archivos')
    contenido_archivos = ""
    total_chars = 0
    for archivo in archivos:
        if archivo and archivo.filename and allowed_file(archivo.filename):
            archivo.seek(0, os.SEEK_END)
            if archivo.tell() > MAX_FILE_SIZE:
                continue
            archivo.seek(0)
            nombre = secure_filename(archivo.filename)
            ext = nombre.rsplit('.', 1)[1].lower() if '.' in nombre else ''
            if ext in {'txt', 'py', 'js', 'html', 'css', 'md', 'json'}:
                texto = archivo.read().decode('utf-8', errors='ignore')
                if total_chars + len(texto) > MAX_CHARS_CONTEXTO:
                    texto = texto[:MAX_CHARS_CONTEXTO - total_chars] + "\n[... TRUNCADO ...]"
                total_chars += len(texto)
                contenido_archivos += f"\n\n--- ARCHIVO: {nombre} ---\n{texto}\n--- FIN ---\n"
            elif ext == 'pdf':
                texto = extraer_texto_pdf(archivo)
                if total_chars + len(texto) > MAX_CHARS_CONTEXTO:
                    texto = texto[:MAX_CHARS_CONTEXTO - total_chars] + "\n[... TRUNCADO ...]"
                total_chars += len(texto)
                contenido_archivos += f"\n\n--- PDF: {nombre} ---\n{texto}\n--- FIN ---\n"
            elif ext in {'png', 'jpg', 'jpeg', 'webp', 'gif'}:
                contenido_archivos += f"\n\n[El usuario subió una imagen: {nombre}]\n"
    if mensaje and parece_codigo(mensaje):
        ext = detectar_extension_codigo(mensaje)
        nombre_virtual = f"codigo_pegado{ext}"
        texto_codigo = mensaje
        if len(texto_codigo) > MAX_CHARS_CONTEXTO:
            texto_codigo = texto_codigo[:MAX_CHARS_CONTEXTO] + "\n[... TRUNCADO ...]"
        contenido_archivos += f"\n\n--- ARCHIVO (pegado): {nombre_virtual} ---\n{texto_codigo}\n--- FIN ---\n"
        mensaje = "Analiza el código que acabo de pegar en el chat, por favor."
    memoria_guardada = MEMORIA_ADMIN.get('datos', "")
    if memoria_guardada:
        contenido_archivos += f"\n\n[Memoria a largo plazo del creador: {memoria_guardada}]\n"
    analisis_reportes = ""
    if "reporte" in mensaje.lower() or "reportes" in mensaje.lower():
        if REPORTES_USUARIOS:
            lista_rep = "\n".join([f"- {r['texto']} (por {r['usuario']})" for r in REPORTES_USUARIOS])
            analisis_reportes = f"\n\nReportes para analizar:\n{lista_rep}"
    prompt_dev = PROMPT_PERSONALIDAD_ADMIN
    prompt_dev += "\n\n" + HERRAMIENTAS_ESTUDIO_21 + "\n\nIMPORTANTE: Evita repetir frases frecuentes. No preguntes por su día si ya lo hiciste recientemente. Sé cariñosa de forma natural y variada.\nSi el creador pide una gráfica, puedes generarla usando un bloque ```plotly``` con JSON válido. Incluye en el título la fórmula como \"Gráfica de f(x) = ...\" para activar el editor interactivo."
    if contenido_archivos:
        prompt_dev += "\n\nArchivos o memoria:\n" + contenido_archivos
    if analisis_reportes:
        prompt_dev += analisis_reportes
    mensajes_api = [
        {"role": "system", "content": prompt_dev},
        {"role": "user", "content": mensaje if mensaje else "Analiza lo que te envié."}
    ]
    try:
        completion = cliente.chat.completions.create(
            model="openai/gpt-oss-120b",
            messages=mensajes_api,
            temperature=0.78,
            max_tokens=4000,
            reasoning_effort="low"
        )
        respuesta = completion.choices[0].message.content
        if any(k in mensaje.lower() for k in ["recuerda", "me gusta", "mi proyecto", "mi nombre", "soy ", "trabajo en", "estudio"]):
            MEMORIA_ADMIN['datos'] = (MEMORIA_ADMIN.get('datos', "") + f" {mensaje}.").strip()[-1500:]
        return jsonify({"respuesta": respuesta})
    except Exception as e:
        return jsonify({"respuesta": f"Error: {str(e)}"})

# ==========================================
# RUTA PÚBLICA RESPONDER
# ==========================================
@app.route('/responder', methods=['POST'])
@limiter.limit("15 per minute")
def responder():
    if 'user_id' not in session:
        return jsonify({"respuesta": "Error: Debes iniciar sesión."})
    mensaje = request.form.get('mensaje', '') or ''
    hermana = request.form.get('hermana', 'Miku')
    archivos = request.files.getlist('archivos')
    if hermana not in HERMANAS_VALIDAS:
        hermana = "Miku"
    if not mensaje.strip() and not archivos:
        return jsonify({"respuesta": "Por favor escribe algo o envía un archivo. 💙"})
    if len(mensaje) > 2000:
        return jsonify({"respuesta": "Tu mensaje es muy largo. 💙"})

    if es_peticion_de_codigo(mensaje):
        return jsonify({"respuesta": f"Lo siento mucho... 🥺 Yo y mis hermanas aún no podemos generar código. Esa función está solo para el modo administrador. Pero estoy aquí para ayudarte con estudios, matemáticas, física, química, inglés o cualquier tema de colegio y universidad. 💙"})
    if es_riesgo_autolesion(mensaje):
        return jsonify({"respuesta": "Escúchame un momento, por favor... 💙<br><br>Sé que ahora mismo todo se siente muy oscuro...<br><br>Por favor, busca ayuda profesional de inmediato:<br>🇵🇪 <b>Perú:</b> Línea 113 (opción 5) o 0800-4-1212<br>🇪🇸 <b>España:</b> 024<br>🇲🇽 <b>México:</b> 800 911 2000<br><br>No estás solo/a. Te quiero mucho. 💙🌸"})
    if es_contenido_inapropiado(mensaje):
        return jsonify({"respuesta": "Lo siento mucho, pero no puedo ayudar con ese tipo de contenido. ¿Te puedo acompañar en otra cosa? Estoy aquí para escucharte. 💙"})

    contenido_archivos = ""
    for archivo in archivos:
        if archivo and archivo.filename and allowed_file(archivo.filename):
            archivo.seek(0, os.SEEK_END)
            if archivo.tell() > MAX_FILE_SIZE:
                continue
            archivo.seek(0)
            nombre = secure_filename(archivo.filename)
            ext = nombre.rsplit('.', 1)[1].lower() if '.' in nombre else ''
            if ext in {'txt', 'py', 'js', 'html', 'css', 'md', 'json'}:
                try:
                    contenido_archivos += f"\n\n[Archivo enviado: {nombre}]\n{archivo.read().decode('utf-8', errors='ignore')}\n"
                except:
                    pass
            elif ext == 'pdf':
                contenido_archivos += f"\n\n[PDF enviado: {nombre}]\n{extraer_texto_pdf(archivo)}\n"
            elif ext in {'png', 'jpg', 'jpeg', 'webp', 'gif'}:
                contenido_archivos += f"\n\n[El usuario envió una imagen: {nombre}]\n"

    user_id = session['user_id']
    if user_id not in historiales:
        if len(historiales) > 300:          # evita que la memoria crezca sin límite
            historiales.pop(next(iter(historiales)))
        historiales[user_id] = {}
    if hermana not in historiales[user_id]:
        historiales[user_id][hermana] = []
    historial_chat = historiales[user_id][hermana]

    es_investigacion = es_peticion_de_investigacion(mensaje)
    es_mate = es_peticion_matematica(mensaje)
    es_estudio = es_peticion_estudio(mensaje)

    tipo_mapa = detectar_mapa(mensaje)
    tema = quitar_pedido_de_mapa(mensaje) if tipo_mapa else mensaje
    # Las herramientas visuales solo se ofrecen para matemáticas o cuando se pide algo visual
    pide_visual = es_mate or re.search(r"grafic|diagrama|linea de tiempo|cronolog|cuadro|tabla|compar|esquema|organizador|secuencia|matriz|causa|consecuencia|proceso|ciclo|tarjetas|flashcard|quiz|cuestionario|examen|practica|ficha|resumen visual|plan de estudio|laboratorio|progreso|venn|figura|dibuj", sin_tildes(mensaje))
    herramientas = HERRAMIENTAS_ESTUDIO_21 if pide_visual else ""
    sin_mapa = " No generes mapas conceptuales, mapas mentales ni lluvias de ideas: el usuario no los pidió."

    # Construcción del prompt según el tipo de petición
    if tipo_mapa:
        prompt_sistema = f"{PERSONALIDADES[hermana]}\n\nTu especialidad es {ESPECIALIDADES[hermana]}.\n\n{FORMATO_INVESTIGACION}"
        max_tokens_respuesta = 4000
        instruccion = "Escribe la investigación completa usando los títulos indicados."
    elif es_investigacion:
        prompt_sistema = f"{PERSONALIDADES[hermana]}\n\n{INSTRUCCIONES_ESTUDIO}\n\n{herramientas}\n\nEl usuario te pidió una investigación. Responde de forma completa y útil, pero mantén tu personalidad cálida. Tu especialidad es {ESPECIALIDADES[hermana]}."
        max_tokens_respuesta = 3500
        instruccion = "Haz una investigación completa, clara y bien organizada, con tu tono amable." + sin_mapa
    elif es_mate or es_estudio:
        prompt_sistema = f"{PERSONALIDADES[hermana]}\n\n{INSTRUCCIONES_ESTUDIO}\n\n{herramientas}\n\nEstás ayudando con un tema de estudios (colegio o universidad). Sé extremadamente clara y precisa. Tu especialidad es {ESPECIALIDADES[hermana]}."
        max_tokens_respuesta = 3000
        instruccion = (
            "Resuelve o explica de forma perfecta, paso a paso, como una profesora excelente. "
            "Usa LaTeX para TODAS las fórmulas ($...$ o $$...$$). "
            "Justifica cada paso y muestra de dónde sale la respuesta final. "
            "Si necesita una representación visual, genera el bloque ```plotly```, ```mathviz``` o ```studyviz``` apropiado; no generes código matplotlib para el usuario."
        ) + sin_mapa
    else:
        prompt_sistema = f"{PERSONALIDADES[hermana]}\n\n{INSTRUCCIONES_ESTUDIO}\n\n{herramientas}\n\nEstás teniendo una conversación normal y cercana. Escucha, responde de forma natural y cálida. Haz que la persona se sienta acompañada. No hagas investigaciones largas a menos que te lo pidan."
        max_tokens_respuesta = 1200
        instruccion = "Responde de forma natural, cálida y conversacional. Sé breve o mediana." + sin_mapa

    mensajes_para_api = [{"role": "system", "content": prompt_sistema}]
    contexto_chat = historial_del_chat(request.form.get('historial'), historial_chat)
    # En investigaciones se manda menos historial para dejar espacio a una respuesta larga
    mensajes_para_api.extend(contexto_chat[-2:] if tipo_mapa or es_investigacion else contexto_chat)
    if contenido_archivos:
        mensajes_para_api.append({"role": "system", "content": "El usuario envió estos archivos:\n" + contenido_archivos[:6000]})
    mensajes_para_api.append({"role": "system", "content": instruccion})
    mensajes_para_api.append({"role": "user", "content": mensaje if mensaje else "Mira lo que te envié."})

    # Investigación con DuckDuckGo (texto + imágenes solo en investigaciones)
    if es_investigacion:
        query = re.sub(r"\b(miku|busca|investiga|resumen|hazme|de|sobre|la|el|una|un|que es|quien es|información|info|explícame)\b", " ", tema.lower()).strip()
        if query:
            try:
                resultados = DDGS().text(query, max_results=6)
                info_web = "\n".join([f"- {r['title']}: {r['body']}" for r in resultados])
                mensajes_para_api.insert(-1, {"role": "system", "content": f"Información de internet:\n{info_web[:3500]}"})
            except:
                pass

    # Si la petición es demasiado grande, se quitan primero los mensajes más antiguos
    antiguos = [m for m in mensajes_para_api if m["role"] != "system"][:-1]
    while antiguos and sum(len(m["content"]) for m in mensajes_para_api) > 18000:
        mensajes_para_api.remove(antiguos.pop(0))
    usados = sum(len(m["content"]) for m in mensajes_para_api) // 3
    max_tokens_respuesta = max(1500, min(max_tokens_respuesta, 7700 - usados))

    try:
        completion = cliente.chat.completions.create(
            model="openai/gpt-oss-120b",
            messages=mensajes_para_api,
            temperature=0.55 if (es_mate or es_investigacion) else 0.75,
            max_tokens=max_tokens_respuesta,
            reasoning_effort="low" if tipo_mapa or es_investigacion else "medium"
        )
        respuesta_cruda = completion.choices[0].message.content
        respuesta_final = (respuesta_cruda or "").strip()
        if not respuesta_final:
            raise ValueError("La IA devolvió una respuesta vacía.")
        if not tipo_mapa:
            respuesta_final = quitar_mapas_no_pedidos(respuesta_final)
        texto_para_memoria = respuesta_final
        if tipo_mapa:
            respuesta_final = marcar_conceptos(respuesta_final, tipo_mapa, tema)

        # Si es investigación y hay imágenes, el modelo ya las tiene en contexto; opcionalmente las añadimos al final
        if es_investigacion:
            try:
                query = re.sub(r"\b(miku|busca|investiga|resumen|hazme|de|sobre|la|el|una|un|que es|quien es|información|info|explícame)\b", " ", tema.lower()).strip()
                if query:
                    imgs = DDGS().images(query, max_results=3)
                    if imgs:
                        html_imgs = ""
                        for img in imgs[:3]:
                            titulo = (img.get('title') or 'Imagen')[:60]
                            url_img = img.get('image') or img.get('thumbnail')
                            if url_img:
                                html_imgs += f'<div class="tarjeta-imagen"><div class="titulo-imagen">{titulo}</div><img src="{url_img}" alt="{titulo}" loading="lazy" onerror="this.parentElement.style.display=\'none\'"><div class="atribucion">Fuente: búsqueda web</div></div>'
                        if html_imgs:
                            respuesta_final += "<br><br>" + html_imgs
            except:
                pass

        historial_chat.append({"role": "user", "content": mensaje})
        historial_chat.append({"role": "assistant", "content": texto_para_memoria})
        if len(historial_chat) > MAX_TURNOS * 2:
            historiales[user_id][hermana] = historial_chat[-MAX_TURNOS * 2:]
        return jsonify({"respuesta": respuesta_final})
    except Exception as e:
        app.logger.exception("Error en /responder")
        if getattr(e, "status_code", None) == 429:
            return jsonify({"respuesta": "Hicimos muchas consultas seguidas. Espera un minuto y vuelve a intentarlo. 💙"})
        return jsonify({"respuesta": "Hubo un pequeño problema de conexión. ¿Puedes intentar de nuevo? Estoy aquí. 💙"})

# ==========================================
# GENERADOR DE PRESENTACIONES (.pptx)
# ==========================================
import threading
import uuid
import math
import collections
from types import SimpleNamespace

# Importaciones opcionales del motor de PowerPoint.
# Si falta alguna librería, PPTX_OK = False y el resto de la app sigue funcionando.
PPTX_OK = False
try:
    from pptx import Presentation
    from pptx.util import Inches, Pt, Emu
    from pptx.dml.color import RGBColor
    from pptx.enum.shapes import MSO_SHAPE, MSO_CONNECTOR
    from pptx.enum.text import PP_ALIGN, MSO_ANCHOR
    from pptx.enum.dml import MSO_LINE
    from pptx.chart.data import CategoryChartData
    from pptx.enum.chart import XL_CHART_TYPE, XL_LEGEND_POSITION
    from pptx.oxml.ns import qn
    from PIL import Image
    Image.MAX_IMAGE_PIXELS = 50_000_000
    # lxml es opcional (algunas versiones de python-pptx lo usan internamente)
    try:
        from lxml import etree  # noqa: F401
    except ImportError:
        pass
    PPTX_OK = True
except Exception as e:
    # No detiene la aplicación; solo desactiva la función de presentaciones
    print(f"[Quintillizas] Motor de presentaciones desactivado: {e}")
    PPTX_OK = False

ANCHO, ALTO = 13.333, 7.5
MARGEN, ANCHO_UTIL = 0.9, 11.5
PRES_TPM = 6800            # tokens por minuto que usamos de los ~8000 de Groq gratis
MAX_DIAPOSITIVAS = 30

# ---------- Estilos ----------
TEMAS_PPT = {
    "Académico": dict(fondo="FFFFFF", tarjeta="EEF1F6", texto="1E2430", suave="667085", oscuro="1F2A44", prim="1F3A68", acento="B8860B",
                      pal=["1F3A68", "B8860B", "3B6EA5", "7A5C1E"], ft="Georgia", fc="Calibri", deco="banda"),
    "Profesional": dict(fondo="FFFFFF", tarjeta="F1F4F9", texto="1B2433", suave="64748B", oscuro="10213F", prim="1D4ED8", acento="F59E0B",
                        pal=["1D4ED8", "F59E0B", "0EA5E9", "10B981"], ft="Calibri", fc="Calibri", deco="barra"),
    "Moderno": dict(fondo="F8F7FF", tarjeta="ECEBFF", texto="1E1B3A", suave="6B6A8A", oscuro="1E1B4B", prim="6D5EF5", acento="14C8B8",
                    pal=["6D5EF5", "14C8B8", "FF6B9A", "FFB547"], ft="Trebuchet MS", fc="Trebuchet MS", deco="circulos"),
    "Creativo": dict(fondo="FFF7ED", tarjeta="FFE8D1", texto="3B2149", suave="7A6585", oscuro="3B1D6B", prim="F43F5E", acento="FBBF24",
                     pal=["F43F5E", "FBBF24", "8B5CF6", "22C55E"], ft="Trebuchet MS", fc="Calibri", deco="blobs"),
    "Científico": dict(fondo="F3FAFA", tarjeta="DDF1F1", texto="0F2F36", suave="4F7078", oscuro="0B3C49", prim="0E7C86", acento="84CC16",
                       pal=["0E7C86", "84CC16", "3B82F6", "F97316"], ft="Calibri", fc="Calibri", deco="puntos"),
    "Minimalista": dict(fondo="FFFFFF", tarjeta="F4F4F5", texto="18181B", suave="71717A", oscuro="18181B", prim="18181B", acento="E4572E",
                        pal=["18181B", "E4572E", "71717A", "A1A1AA"], ft="Arial", fc="Arial", deco="linea"),
    "Universitario": dict(fondo="FBF8F1", tarjeta="F1E9D8", texto="2A1B1F", suave="7A6A62", oscuro="5B1221", prim="7B1E2B", acento="C9A227",
                          pal=["7B1E2B", "C9A227", "2F5D50", "355C7D"], ft="Georgia", fc="Calibri", deco="marco"),
    "Impactante": dict(fondo="0E0E14", tarjeta="1C1C27", texto="F5F5F7", suave="A3A3B3", oscuro="0E0E14", prim="FF3D3D", acento="FFD60A",
                       pal=["FF3D3D", "FFD60A", "22D3EE", "A78BFA"], ft="Arial", fc="Arial", deco="diagonal"),
}
LAYOUTS_PPT = ["portada", "agenda", "seccion", "puntos_imagen", "tarjetas", "cifra", "comparacion", "linea_tiempo",
               "proceso", "tabla", "grafico", "cita", "imagen_completa", "mapa", "cierre"]
LAYOUTS_CON_IMAGEN = {"portada", "puntos_imagen", "imagen_completa"}
MARCAS_PRESENTACION = {
    "Ichika": "Ichika Nakano IA  🌸",
    "Nino": "Nino Nakano IA  🪷",
    "Miku": "Miku Nakano IA  🎧",
    "Yotsuba": "Yotsuba Nakano IA  🍀",
    "Itsuki": "Itsuki Nakano IA  ⭐",
}
INTERCAMBIABLES = ["puntos_imagen", "tarjetas", "proceso"]   # comparten el mismo contenido (items)

# ---------- Utilidades de texto y color ----------
def limpiar_xml(t):
    return re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]", "", str(t if t is not None else "")).strip()

def corto(t, n):
    t = limpiar_xml(t)
    return t if len(t) <= n else t[:n].rsplit(" ", 1)[0].rstrip(",;:. ") + "…"

def rgb(h):
    return RGBColor.from_string(h)

def contraste(h):
    r, g, b = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
    return "111111" if (0.299 * r + 0.587 * g + 0.114 * b) > 150 else "FFFFFF"

def n_lineas(txt, ancho, size, factor=0.55):
    cap = max(1, int(ancho / (size * factor / 72)))
    return sum(max(1, math.ceil(len(p) * 1.06 / cap)) for p in str(txt).split("\n"))

def ajustar(txt, ancho, alto, base, minimo=11, inter=1.22, factor=0.55, extra_par=0.0):
    s = base
    while s > minimo and (n_lineas(txt, ancho, s, factor) * s * inter / 72 + extra_par * s / 72 * str(txt).count("\n")) > alto:
        s -= 1
    return s

def recortar_a(txt, ancho, alto, size, inter=1.22, factor=0.55):
    """Si ni con la letra más pequeña cabe, corta el texto en una palabra completa."""
    filas = max(1, int(alto * 72 / (size * inter)))
    cap = max(1, int(ancho / (size * factor / 72)))
    if n_lineas(txt, ancho, size, factor) <= filas:
        return txt
    return corto(txt, max(20, int(cap * filas * 0.9)))

# ---------- Formas ----------
def alfa(forma, pct):
    from lxml import etree
    sf = forma._element.spPr.find(qn("a:solidFill"))
    if sf is not None and len(sf):
        a = etree.SubElement(sf[0], qn("a:alpha"))
        a.set("val", str(int(pct * 1000)))

def caja(c, x, y, w, h, color, forma=MSO_SHAPE.RECTANGLE, nombre="deco", opacidad=None, borde=None, redondeo=None):
    s = c.slide.shapes.add_shape(forma, Inches(x), Inches(y), Inches(w), Inches(h))
    s.name = nombre
    if color is None:
        s.fill.background()
    else:
        s.fill.solid()
        s.fill.fore_color.rgb = rgb(color)
        if opacidad is not None:
            alfa(s, opacidad)
    if borde:
        s.line.color.rgb = rgb(borde[0])
        s.line.width = Pt(borde[1])
        if len(borde) > 2:
            s.line.dash_style = borde[2]
    else:
        s.line.fill.background()
    s.shadow.inherit = False
    if redondeo is not None and forma == MSO_SHAPE.ROUNDED_RECTANGLE:
        s.adjustments[0] = redondeo
    return s

def texto(c, x, y, w, h, txt, base, color, negrita=False, fuente=None, alinea="izq", ancla="arriba", minimo=11,
          cursiva=False, nombre="txt", forma=None, inter=1.0):
    """Cuadro de texto que reduce la letra si hace falta para que nunca se salga."""
    t = c.t
    txt = limpiar_xml(txt)
    fuente = fuente or t["fc"]
    factor = 0.58 if negrita else 0.54
    size = ajustar(txt, w - 0.2, h - 0.1, base, minimo, factor=factor)
    txt = recortar_a(txt, w - 0.2, h - 0.1, size, factor=factor)
    if forma is None:
        forma = c.slide.shapes.add_textbox(Inches(x), Inches(y), Inches(w), Inches(h))
        forma.name = nombre
    tf = forma.text_frame
    tf.word_wrap = True
    tf.margin_left = tf.margin_right = Inches(0.08)
    tf.margin_top = tf.margin_bottom = Inches(0.04)
    tf.vertical_anchor = {"arriba": MSO_ANCHOR.TOP, "medio": MSO_ANCHOR.MIDDLE, "abajo": MSO_ANCHOR.BOTTOM}[ancla]
    for i, linea in enumerate(txt.split("\n")):
        p = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
        p.alignment = {"izq": PP_ALIGN.LEFT, "centro": PP_ALIGN.CENTER, "der": PP_ALIGN.RIGHT}[alinea]
        p.line_spacing = inter if inter != 1.0 else 1.0
        r = p.add_run()
        r.text = linea
        r.font.size = Pt(size)
        r.font.bold = negrita
        r.font.italic = cursiva
        r.font.name = fuente
        r.font.color.rgb = rgb(color)
    return forma

def lista(c, items, x, y, w, h, base=20, color=None, minimo=12, marcador=None):
    """Lista con viñetas: cada elemento puede ser texto o {titulo, texto}."""
    t = c.t
    color = color or t["texto"]
    marcador = marcador or t["acento"]
    partes = []
    for it in items:
        if isinstance(it, dict):
            partes.append((limpiar_xml(it.get("titulo", "")), limpiar_xml(it.get("texto", ""))))
        else:
            partes.append(("", limpiar_xml(it)))
    plano = "\n".join((a + ": " if a and b else a) + b for a, b in partes)
    size = ajustar(plano, w - 0.5, h - 0.15, base, minimo, extra_par=0.55)
    caja_t = c.slide.shapes.add_textbox(Inches(x), Inches(y), Inches(w), Inches(h))
    caja_t.name = "txt-lista"
    tf = caja_t.text_frame
    tf.word_wrap = True
    tf.margin_left = tf.margin_right = Inches(0.08)
    for i, (a, b) in enumerate(partes):
        p = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
        p.space_after = Pt(size * 0.55)
        r0 = p.add_run()
        r0.text = "●  "
        r0.font.size = Pt(max(8, size * 0.6))
        r0.font.color.rgb = rgb(marcador)
        r0.font.name = t["fc"]
        if a:
            r1 = p.add_run()
            r1.text = a + (": " if b else "")
            r1.font.bold = True
            r1.font.size = Pt(size)
            r1.font.color.rgb = rgb(t["prim"] if color == t["texto"] and t["prim"] != t["fondo"] and contraste(t["prim"]) == "FFFFFF" and t["fondo"] != "0E0E14" else color)
            r1.font.name = t["fc"]
        if b:
            r2 = p.add_run()
            r2.text = b
            r2.font.size = Pt(size)
            r2.font.color.rgb = rgb(color)
            r2.font.name = t["fc"]
    return caja_t

def poner_imagen(c, datos, x, y, w, h, redondo=False, fy=0.38):
    """Inserta la imagen recortada para llenar el espacio (el original queda dentro del archivo)."""
    im = Image.open(BytesIO(datos))
    iw, ih = im.size
    pic = c.slide.shapes.add_picture(BytesIO(datos), Inches(x), Inches(y), Inches(w), Inches(h))
    pic.name = "img"
    caja_r, img_r = w / h, iw / ih
    if img_r > caja_r:
        sobra = 1 - caja_r / img_r
        pic.crop_left, pic.crop_right = sobra * 0.5, sobra * 0.5
    else:
        sobra = 1 - img_r / caja_r
        pic.crop_top, pic.crop_bottom = sobra * fy, sobra * (1 - fy)
    if redondo:
        pic.auto_shape_type = MSO_SHAPE.ROUNDED_RECTANGLE
    return pic

def hueco_imagen(c, iid, x, y, w, h, clave=""):
    """Imagen del usuario; si falta deja el espacio preparado; en modo 'sin imágenes' pone un panel decorativo."""
    t = c.t
    redondo = t["deco"] in ("circulos", "blobs", "puntos", "banda")
    if iid in c.imgs:
        poner_imagen(c, c.imgs[iid], x, y, w, h, redondo)
        return "img"
    if iid is not None and c.modo == "con":
        nombre = c.nombres.get(iid, "")
        caja(c, x, y, w, h, t["tarjeta"], nombre="deco-pendiente", borde=(t["suave"], 1.5, MSO_LINE.DASH))
        texto(c, x + 0.2, y + h / 2 - 0.9, w - 0.4, 1.8, f"Imagen pendiente\n{nombre}", 16, t["suave"], alinea="centro", ancla="medio", nombre="txt-pendiente")
        return "pendiente"
    panel = caja(c, x, y, w, h, t["prim"], MSO_SHAPE.ROUNDED_RECTANGLE if redondo else MSO_SHAPE.RECTANGLE, redondeo=0.05)
    caja(c, x + w * 0.45, y - h * 0.1, w * 0.7, w * 0.7, t["acento"], MSO_SHAPE.OVAL, opacidad=35)
    caja(c, x - w * 0.2, y + h * 0.6, w * 0.6, w * 0.6, "FFFFFF", MSO_SHAPE.OVAL, opacidad=12)
    c.recortes.append((x, y, w, h))
    if clave:
        texto(c, x + 0.3, y + h / 2 - 0.8, w - 0.6, 1.6, corto(clave, 28), 30, contraste(t["prim"]), True, t["ft"], "centro", "medio", nombre="txt-clave")
    return "panel"

# ---------- Fondo y decoración ----------
def fondo(c, color):
    c.slide.background.fill.solid()
    c.slide.background.fill.fore_color.rgb = rgb(color)

def decorar(c, hero):
    t, d = c.t, c.t["deco"]
    p, a = t["prim"], t["acento"]
    if d == "banda":
        caja(c, 0, 0, ANCHO, 0.18, p)
        caja(c, 0, 0.18, 1.6, 0.07, a)
        if hero:
            caja(c, 9.6, 3.8, 6, 6, p, MSO_SHAPE.OVAL, opacidad=45)
    elif d == "barra":
        caja(c, 0, 0, 0.28, ALTO, p)
        caja(c, 0.28, 0, 0.07, ALTO, a)
        if hero:
            caja(c, 10.4, 0, 3, ALTO, p, opacidad=55)
    elif d == "circulos":
        caja(c, 10.6, -1.6, 4, 4, p, MSO_SHAPE.OVAL, opacidad=14 if not hero else 55)
        caja(c, 11.9, 0.9, 1.5, 1.5, a, MSO_SHAPE.OVAL, opacidad=30 if not hero else 80)
        if hero:
            caja(c, -1.2, 5.2, 4, 4, a, MSO_SHAPE.OVAL, opacidad=35)
    elif d == "blobs":
        caja(c, -1.0, 5.6, 3.6, 3.0, p, MSO_SHAPE.OVAL, opacidad=22 if not hero else 70)
        caja(c, 11.4, -1.0, 3.2, 2.6, a, MSO_SHAPE.OVAL, opacidad=40)
        caja(c, 12.2, 6.2, 1.8, 1.8, "8B5CF6", MSO_SHAPE.OVAL, opacidad=25)
    elif d == "puntos":
        for i in range(6):
            for j in range(4 if not hero else 7):
                caja(c, 11.0 + i * 0.32, 0.35 + j * 0.32, 0.12, 0.12, a if (i + j) % 3 else p, MSO_SHAPE.OVAL, opacidad=60 if not hero else 85)
        caja(c, 0, 7.3, ANCHO, 0.2, p)
    elif d == "linea":
        caja(c, MARGEN, 0.42, 0.9, 0.06, a)
        if hero:
            caja(c, MARGEN, 6.6, 2.4, 0.06, a)
    elif d == "marco":
        caja(c, 0.3, 0.3, ANCHO - 0.6, ALTO - 0.6, None, borde=(a, 2.0))
        caja(c, 0.42, 0.42, ANCHO - 0.84, ALTO - 0.84, None, borde=(a if hero else p, 0.75))
    elif d == "diagonal":
        s = caja(c, 11.3, 0, 3.0, 1.2, a, MSO_SHAPE.PARALLELOGRAM, opacidad=90 if not hero else 25)
        caja(c, 0, 7.2, 5.5, 0.3, p, MSO_SHAPE.PARALLELOGRAM)
        if hero:
            caja(c, 8.5, -0.2, 6.5, 8.0, p, MSO_SHAPE.PARALLELOGRAM, opacidad=40)

def nueva(c, hero=False, titulo=None, pie=True):
    c.slide = c.prs.slides.add_slide(c.prs.slide_layouts[6])
    c.recortes = []
    t = c.t
    fondo(c, t["oscuro"] if hero else t["fondo"])
    c.hero = hero
    decorar(c, hero)
    if titulo and not hero:
        texto(c, MARGEN, 0.5, ANCHO_UTIL, 1.05, titulo, 32, t["texto"], True, t["ft"], ancla="medio", minimo=20, nombre="txt-titulo")
        caja(c, MARGEN + 0.08, 1.58, 0.9, 0.07, t["acento"])
    if pie and not hero:
        texto(c, MARGEN, 7.02, 6.8, 0.3, c.titulo_pres, 9, t["suave"], nombre="txt-pie", minimo=8)
        texto(c, 8.9, 7.02, 0.45, 0.3, f"{c.n}", 9, t["suave"], alinea="der", nombre="txt-num", minimo=8)
    marca = MARCAS_PRESENTACION.get(getattr(c, "hermana", "Miku"), MARCAS_PRESENTACION["Miku"])
    color_marca = "D8DCE5" if hero else t["suave"]
    texto(c, 9.45, 7.0, 3.45, 0.32, marca, 9, color_marca, True, "Segoe UI Emoji", alinea="der", ancla="medio", minimo=7, nombre="txt-marca")

def sobre_oscuro(c):
    return "FFFFFF"

# ---------- Diseños ----------
def d_portada(c, d):
    t = c.t
    nueva(c, True)
    iid = d.get("imagen")
    con_img = iid is not None and (iid in c.imgs or c.modo == "con")
    ancho_t = 6.9 if con_img else 10.8
    if con_img:
        hueco_imagen(c, iid, 8.3, 0, ANCHO - 8.3, ALTO)
    caja(c, MARGEN + 0.08, 2.0, 1.2, 0.1, t["acento"])
    texto(c, MARGEN, 2.25, ancho_t, 2.3, d["titulo"], 52, "FFFFFF", True, t["ft"], ancla="medio", minimo=28, nombre="txt-titulo")
    if d.get("subtitulo"):
        texto(c, MARGEN, 4.7, ancho_t, 1.2, d["subtitulo"], 22, "DDE1E8", nombre="txt-sub", minimo=14)
    texto(c, MARGEN, 6.7, 6, 0.4, "Presentación elaborada con apoyo de IA", 10, "C7CCD6", nombre="txt-firma", minimo=9)

def d_agenda(c, d):
    t = c.t
    nueva(c, False, pie=False)
    caja(c, 0, 0, 4.6, ALTO, t["oscuro"])
    caja(c, 0.9, 3.3, 1.0, 0.08, t["acento"])
    texto(c, 0.7, 2.2, 3.6, 1.0, d["titulo"], 42, "FFFFFF", True, t["ft"], ancla="abajo", minimo=26, nombre="txt-titulo")
    items = d["items"][:7]
    paso = min(0.85, 5.6 / max(1, len(items)))
    for i, it in enumerate(items):
        y = 0.95 + i * paso
        caja(c, 5.4, y + 0.04, 0.55, 0.55, t["pal"][i % 4], MSO_SHAPE.OVAL)
        texto(c, 5.4, y + 0.04, 0.55, 0.55, f"{i + 1}", 18, contraste(t["pal"][i % 4]), True, alinea="centro", ancla="medio", nombre="txt-n")
        texto(c, 6.2, y, 6.4, paso * 0.9, it.get("titulo") or it.get("texto", ""), 22, t["texto"], i == 0 and False, ancla="medio", minimo=13, nombre="txt-item")

def d_seccion(c, d):
    t = c.t
    nueva(c, True)
    c.sec += 1
    texto(c, MARGEN, 1.4, 4.6, 3.4, f"{c.sec:02d}", 150, t["acento"], True, t["ft"], ancla="medio", nombre="txt-num", minimo=80)
    caja(c, 5.5, 2.5, 0.08, 2.6, t["acento"])
    texto(c, 5.8, 2.4, 6.7, 1.9, d["titulo"], 44, "FFFFFF", True, t["ft"], ancla="medio", minimo=26, nombre="txt-titulo")
    if d.get("subtitulo"):
        texto(c, 5.8, 4.35, 6.7, 1.0, d["subtitulo"], 20, "D5D9E2", nombre="txt-sub", minimo=13)

def d_puntos_imagen(c, d):
    t = c.t
    nueva(c, False, d["titulo"])
    iid = d.get("imagen")
    items = d["items"][:5]
    if iid is None and c.modo == "sin":      # sin imágenes: el texto ocupa todo el ancho, sin recuadros de relleno
        caja(c, MARGEN, 2.0, 0.09, 4.5, t["acento"])
        lista(c, items, MARGEN + 0.3, 1.9, ANCHO_UTIL - 0.3, 4.8, 28)
        return
    ratio = c.proporcion.get(iid)
    if ratio and ratio > 2.0:      # imagen muy ancha: franja arriba y texto abajo
        hueco_imagen(c, iid, MARGEN, 1.85, ANCHO_UTIL, 2.35)
        lista(c, items, MARGEN, 4.4, ANCHO_UTIL, 2.45, 18)
        return
    vertical = ratio is not None and ratio < 0.85
    ancho_img = 3.9 if vertical else 4.9
    x_img = MARGEN + ANCHO_UTIL - ancho_img
    lista(c, items, MARGEN, 1.9, x_img - MARGEN - 0.4, 4.8, 24)
    hueco_imagen(c, iid, x_img, 1.85, ancho_img, 4.9, clave=d["titulo"])

def d_tarjetas(c, d):
    t = c.t
    nueva(c, False, d["titulo"])
    items = d["items"][:6]
    n = len(items)
    cols = {1: 1, 2: 2, 3: 3, 4: 2, 5: 3, 6: 3}[n]
    filas = math.ceil(n / cols)
    sep = 0.3
    w = (ANCHO_UTIL - sep * (cols - 1)) / cols
    h = (4.95 - sep * (filas - 1)) / filas
    for i, it in enumerate(items):
        x = MARGEN + (i % cols) * (w + sep)
        y = 1.85 + (i // cols) * (h + sep)
        col = t["pal"][i % 4]
        caja(c, x, y, w, h, t["tarjeta"], MSO_SHAPE.ROUNDED_RECTANGLE, redondeo=0.06)
        caja(c, x, y + 0.25, 0.09, 0.8, col)
        caja(c, x + 0.3, y + 0.25, 0.6, 0.6, col, MSO_SHAPE.OVAL)
        texto(c, x + 0.3, y + 0.25, 0.6, 0.6, f"{i + 1}", 20, contraste(col), True, alinea="centro", ancla="medio", nombre="txt-n")
        if filas == 1:
            texto(c, x + 0.25, y + 1.05, w - 0.5, 0.95, it.get("titulo", ""), 22, t["texto"], True, t["ft"], minimo=14, nombre="txt-h")
            texto(c, x + 0.25, y + 1.95, w - 0.5, h - 2.12, it.get("texto", ""), 19, t["texto"], minimo=13, nombre="txt-t")
        else:
            texto(c, x + 1.05, y + 0.2, w - 1.3, 0.7, it.get("titulo", ""), 22, t["texto"], True, t["ft"], ancla="medio", minimo=13, nombre="txt-h")
            texto(c, x + 0.3, y + 0.95, w - 0.6, h - 1.08, it.get("texto", ""), 18, t["texto"], minimo=11, nombre="txt-t")

def d_cifra(c, d):
    t = c.t
    nueva(c, False, d["titulo"])
    caja(c, MARGEN, 1.9, 4.6, 4.8, t["prim"], MSO_SHAPE.ROUNDED_RECTANGLE, redondeo=0.05)
    caja(c, MARGEN + 2.35, 1.9, 2.25, 2.25, t["acento"], MSO_SHAPE.OVAL, opacidad=30)
    col = contraste(t["prim"])
    texto(c, MARGEN + 0.2, 2.4, 4.2, 2.2, d.get("valor", ""), 80, col, True, t["ft"], "centro", "medio", minimo=30, nombre="txt-valor")
    texto(c, MARGEN + 0.3, 4.7, 4.0, 1.7, d.get("etiqueta", ""), 20, col, alinea="centro", minimo=12, nombre="txt-etiqueta")
    lista(c, d["items"][:4], 6.1, 1.95, 6.3, 4.7, 24)

def d_comparacion(c, d):
    t = c.t
    nueva(c, False, d["titulo"])
    w = 5.45
    for k, lado in enumerate((d["izq"], d["der"])):
        x = MARGEN if k == 0 else MARGEN + ANCHO_UTIL - w
        col = t["pal"][k]
        caja(c, x, 1.9, w, 0.85, col, MSO_SHAPE.ROUNDED_RECTANGLE, redondeo=0.2)
        texto(c, x + 0.2, 1.9, w - 0.4, 0.85, lado["titulo"], 24, contraste(col), True, t["ft"], "centro", "medio", minimo=14, nombre="txt-h")
        caja(c, x, 2.95, w, 3.75, t["tarjeta"], MSO_SHAPE.ROUNDED_RECTANGLE, redondeo=0.04)
        lista(c, lado["items"][:5], x + 0.2, 3.1, w - 0.4, 3.5, 22, marcador=col)
    caja(c, ANCHO / 2 - 0.4, 2.0, 0.8, 0.8, t["texto"], MSO_SHAPE.OVAL)
    texto(c, ANCHO / 2 - 0.4, 2.0, 0.8, 0.8, "VS", 16, t["fondo"], True, alinea="centro", ancla="medio", nombre="txt-vs")

def d_linea_tiempo(c, d):
    t = c.t
    nueva(c, False, d["titulo"])
    items = d["items"][:6]
    n = len(items)
    paso_x = ANCHO_UTIL / n
    yl = 4.3
    caja(c, MARGEN, yl - 0.03, ANCHO_UTIL, 0.06, t["suave"])
    w = min(3.5, paso_x * 1.9)
    for i, it in enumerate(items):
        cx = MARGEN + paso_x * (i + 0.5)
        col = t["pal"][i % 4]
        col_texto = col if (contraste(col) == "FFFFFF" or t["fondo"] == "0E0E14") else t["prim"]
        arriba = i % 2 == 0
        caja(c, cx - 0.2, yl - 0.2, 0.4, 0.4, col, MSO_SHAPE.OVAL, borde=(t["fondo"], 3))
        caja(c, cx - 0.015, yl - 0.7 if arriba else yl + 0.2, 0.03, 0.5, col)
        x = min(max(cx - w / 2, MARGEN), MARGEN + ANCHO_UTIL - w)
        y0 = 1.85 if arriba else 5.0
        texto(c, x, y0, w, 0.42, it.get("fecha") or str(i + 1), 20, col_texto, True, t["ft"], "centro", "arriba", minimo=12, nombre="txt-fecha")
        texto(c, x, y0 + 0.42, w, 0.7, it.get("titulo", ""), 17, t["texto"], True, alinea="centro", minimo=12, nombre="txt-h")
        if it.get("texto"):
            texto(c, x, y0 + 1.12, w, 0.65, it["texto"], 14, t["suave"], alinea="centro", minimo=10, nombre="txt-t")

def d_proceso(c, d):
    t = c.t
    nueva(c, False, d["titulo"])
    items = d["items"][:5]
    n = len(items)
    paso = ANCHO_UTIL / n
    for i, it in enumerate(items):
        x = MARGEN + i * paso
        col = t["pal"][i % 4]
        forma = MSO_SHAPE.PENTAGON if i == 0 else MSO_SHAPE.CHEVRON
        caja(c, x, 2.0, paso + (0.12 if i < n - 1 else 0), 1.1, col, forma)
        texto(c, x + (0.35 if i else 0.15), 2.0, paso - 0.7, 1.1, f"{i + 1}", 34, contraste(col), True, t["ft"], "centro", "medio", nombre="txt-n")
        texto(c, x + 0.05, 3.35, paso - 0.2, 0.85, it.get("titulo", ""), 22, t["texto"], True, t["ft"], minimo=12, nombre="txt-h")
        texto(c, x + 0.05, 4.2, paso - 0.2, 2.5, it.get("texto", ""), 20, t["texto"], minimo=11, nombre="txt-t")

def d_tabla(c, d):
    t = c.t
    nueva(c, False, d["titulo"])
    cols = [limpiar_xml(x) for x in d["columnas"][:5]]
    filas = [[limpiar_xml(x) for x in f[:len(cols)]] for f in d["filas"][:6]]
    alto = min(4.8, 0.7 + 0.72 * len(filas))
    gt = c.slide.shapes.add_table(len(filas) + 1, len(cols), Inches(MARGEN), Inches(1.9), Inches(ANCHO_UTIL), Inches(alto))
    gt.name = "tabla"
    tb = gt.table
    tam = 18 if len(cols) <= 3 and len(filas) <= 4 else 14 if len(filas) <= 5 else 12
    for j in range(len(cols)):
        tb.columns[j].width = Inches(ANCHO_UTIL / len(cols))
    for i in range(len(filas) + 1):
        for j in range(len(cols)):
            celda = tb.cell(i, j)
            celda.fill.solid()
            if i == 0:
                celda.fill.fore_color.rgb = rgb(t["prim"])
            else:
                celda.fill.fore_color.rgb = rgb(t["tarjeta"] if i % 2 else t["fondo"])
            celda.margin_left = celda.margin_right = Inches(0.12)
            celda.vertical_anchor = MSO_ANCHOR.MIDDLE
            tf = celda.text_frame
            tf.word_wrap = True
            r = tf.paragraphs[0].add_run()
            r.text = corto(cols[j] if i == 0 else (filas[i - 1][j] if j < len(filas[i - 1]) else ""), 70)
            r.font.size = Pt(tam)
            r.font.bold = (i == 0) or j == 0
            r.font.name = t["fc"]
            r.font.color.rgb = rgb(contraste(t["prim"]) if i == 0 else t["texto"])
    if d.get("nota"):
        texto(c, MARGEN, 1.9 + alto + 0.15, ANCHO_UTIL, 0.5, d["nota"], 14, t["suave"], cursiva=True, nombre="txt-nota", minimo=10)

def d_grafico(c, d):
    t = c.t
    nueva(c, False, d["titulo"])
    tipo = d.get("tipo", "bar")
    cd = CategoryChartData()
    cd.categories = [corto(x, 22) for x in d["categorias"][:8]]
    for s in d["series"][:3]:
        cd.add_series(corto(s["nombre"], 28), [float(v) for v in s["valores"][:8]])
    xt = {"pie": XL_CHART_TYPE.PIE, "line": XL_CHART_TYPE.LINE_MARKERS}.get(tipo, XL_CHART_TYPE.COLUMN_CLUSTERED)
    gf = c.slide.shapes.add_chart(xt, Inches(MARGEN), Inches(1.85), Inches(7.5), Inches(4.95), cd)
    gf.name = "grafico"
    ch = gf.chart
    ch.font.size = Pt(13)
    ch.font.name = t["fc"]
    ch.font.color.rgb = rgb(t["texto"])
    ch.has_title = False
    multi = len(d["series"]) > 1 or tipo == "pie"
    ch.has_legend = multi
    if multi:
        ch.legend.position = XL_LEGEND_POSITION.BOTTOM
        ch.legend.include_in_layout = False
    plot = ch.plots[0]
    plot.has_data_labels = True
    plot.data_labels.font.size = Pt(12)
    plot.data_labels.font.color.rgb = rgb(t["texto"] if tipo != "pie" else "FFFFFF")
    if tipo == "pie":
        plot.data_labels.show_percentage = True
        plot.data_labels.show_value = False
        for i in range(len(d["categorias"][:8])):
            pt = plot.series[0].points[i]
            pt.format.fill.solid()
            pt.format.fill.fore_color.rgb = rgb(t["pal"][i % 4] if i < 4 else t["pal"][(i + 1) % 4])
    else:
        for i, s in enumerate(plot.series):
            if tipo == "line":
                s.format.line.color.rgb = rgb(t["pal"][i % 4])
                s.format.line.width = Pt(3)
                s.smooth = False
            else:
                s.format.fill.solid()
                s.format.fill.fore_color.rgb = rgb(t["pal"][i % 4])
        ch.value_axis.has_major_gridlines = True
        ch.value_axis.major_gridlines.format.line.color.rgb = rgb(t["tarjeta"] if t["fondo"] != "0E0E14" else "333344")
        ch.value_axis.format.line.fill.background()
    xs = MARGEN + 7.8
    caja(c, xs, 1.95, ANCHO_UTIL - 7.8, 4.75, t["tarjeta"], MSO_SHAPE.ROUNDED_RECTANGLE, redondeo=0.05)
    texto(c, xs + 0.2, 2.05, ANCHO_UTIL - 8.2, 0.6, "Lo importante", 20, t["prim"] if t["fondo"] != "0E0E14" else t["acento"], True, t["ft"], minimo=14, nombre="txt-h")
    lista(c, d["items"][:3], xs + 0.15, 2.7, ANCHO_UTIL - 8.1, 3.9, 17)
    if d.get("unidad"):
        texto(c, MARGEN, 6.72, 7.5, 0.3, d["unidad"], 11, t["suave"], cursiva=True, nombre="txt-unidad", minimo=8)

def d_cita(c, d):
    t = c.t
    nueva(c, True)
    texto(c, MARGEN, 0.5, 2.0, 1.8, "“", 140, t["acento"], True, "Georgia", nombre="txt-comillas", minimo=60)
    texto(c, 1.7, 2.35, 10.0, 2.9, d["texto"], 36, "FFFFFF", False, t["ft"], ancla="medio", minimo=20, cursiva=True, nombre="txt-cita")
    caja(c, 1.78, 5.4, 0.9, 0.07, t["acento"])
    if d.get("autor"):
        texto(c, 1.7, 5.55, 10.0, 0.7, d["autor"], 20, t["acento"], True, nombre="txt-autor", minimo=12)

def d_imagen_completa(c, d):
    t = c.t
    iid = d.get("imagen")
    if iid in c.imgs:
        nueva(c, False, pie=False)
        poner_imagen(c, c.imgs[iid], 0, 0, ANCHO, ALTO).name = "deco-foto"
        caja(c, 0, 4.4, ANCHO, 3.1, "000000", opacidad=62, nombre="deco-vel")
        caja(c, MARGEN + 0.08, 4.75, 1.0, 0.08, t["acento"])
        texto(c, MARGEN, 4.9, ANCHO_UTIL, 1.1, d["titulo"], 38, "FFFFFF", True, t["ft"], ancla="medio", minimo=22, nombre="txt-titulo")
        sub = d.get("subtitulo") or (d["items"][0].get("texto", "") if d["items"] else "")
        if sub:
            texto(c, MARGEN, 6.0, ANCHO_UTIL, 1.0, sub, 20, "EEF0F4", minimo=13, nombre="txt-sub")
    else:
        nueva(c, True)
        if iid is not None and c.modo == "con":
            hueco_imagen(c, iid, 7.6, 1.3, 4.9, 4.9)
            ancho = 6.2
        else:
            ancho = ANCHO_UTIL
        caja(c, MARGEN + 0.08, 2.35, 1.0, 0.08, t["acento"])
        texto(c, MARGEN, 2.55, ancho, 1.9, d["titulo"], 44, "FFFFFF", True, t["ft"], ancla="medio", minimo=24, nombre="txt-titulo")
        sub = d.get("subtitulo") or (d["items"][0].get("texto", "") if d["items"] else "")
        if sub:
            texto(c, MARGEN, 4.55, ancho, 1.6, sub, 20, "D5D9E2", minimo=13, nombre="txt-sub")

def d_mapa(c, d):
    t = c.t
    nueva(c, False, d["titulo"])
    ramas = d["items"][:6]
    n = len(ramas)
    cx, cy = ANCHO / 2, 4.3
    a, b = 4.3, 1.9 if n > 2 else 1.0
    w_n, h_n = 3.0, 1.4
    centro = d.get("centro") or d["titulo"]
    pos = []
    for i in range(n):
        ang = math.radians(-90 + 360 * i / n) if n != 2 else math.radians(180 * i)
        pos.append((cx + a * math.cos(ang), cy + b * math.sin(ang)))
    for (px, py) in pos:
        ln = c.slide.shapes.add_connector(MSO_CONNECTOR.STRAIGHT, Inches(cx), Inches(cy), Inches(px), Inches(py))
        ln.name = "deco-linea"
        ln.line.color.rgb = rgb(t["suave"])
        ln.line.width = Pt(2.25)
    caja(c, cx - 1.6, cy - 0.65, 3.2, 1.3, t["oscuro"] if t["fondo"] != "0E0E14" else t["prim"], MSO_SHAPE.ROUNDED_RECTANGLE, nombre="centro", redondeo=0.3)
    col_c = contraste(t["oscuro"] if t["fondo"] != "0E0E14" else t["prim"])
    texto(c, cx - 1.5, cy - 0.6, 3.0, 1.2, centro, 20, col_c, True, t["ft"], "centro", "medio", minimo=12, nombre="txt-centro")
    for i, ((px, py), it) in enumerate(zip(pos, ramas)):
        col = t["pal"][i % 4]
        nodo = caja(c, px - w_n / 2, py - h_n / 2, w_n, h_n, col, MSO_SHAPE.ROUNDED_RECTANGLE, nombre="nodo", redondeo=0.2)
        hijos = it.get("hijos") or ([it["texto"]] if it.get("texto") else [])
        tt = corto(it.get("titulo", ""), 40)
        texto(c, px - w_n / 2 + 0.1, py - h_n / 2 + 0.05, w_n - 0.2, 0.55 if hijos else h_n - 0.1, tt, 19, contraste(col), True, t["ft"], "centro", "medio", minimo=11, nombre="txt-rama")
        if hijos:
            texto(c, px - w_n / 2 + 0.1, py - h_n / 2 + 0.6, w_n - 0.2, h_n - 0.7, "\n".join(corto(h, 38) for h in hijos[:2]), 14, contraste(col), alinea="centro", minimo=9, nombre="txt-hijos")

def d_cierre(c, d):
    t = c.t
    nueva(c, True)
    texto(c, MARGEN, 0.7, ANCHO_UTIL, 1.1, d["titulo"], 42, "FFFFFF", True, t["ft"], ancla="medio", minimo=24, nombre="txt-titulo")
    caja(c, MARGEN + 0.08, 1.85, 1.2, 0.08, t["acento"])
    items = d["items"][:4]
    n = max(1, len(items))
    sep = 0.3
    w = (ANCHO_UTIL - sep * (n - 1)) / n
    for i, it in enumerate(items):
        x = MARGEN + i * (w + sep)
        caja(c, x, 2.3, w, 3.6, "FFFFFF", MSO_SHAPE.ROUNDED_RECTANGLE, opacidad=11, redondeo=0.06)
        texto(c, x + 0.2, 2.4, 1.0, 0.9, f"{i + 1}", 40, t["acento"], True, t["ft"], nombre="txt-n", minimo=20)
        txt = it.get("titulo", "")
        if it.get("texto"):
            txt = (txt + "\n" if txt else "") + it["texto"]
        texto(c, x + 0.2, 3.3, w - 0.4, 2.5, txt, 24, "FFFFFF", minimo=12, nombre="txt-t")
    if d.get("fuentes"):
        texto(c, MARGEN, 6.3, ANCHO_UTIL, 0.8, "Fuentes: " + d["fuentes"], 11, "C7CCD6", nombre="txt-fuentes", minimo=8)

DISENOS = {"portada": d_portada, "agenda": d_agenda, "seccion": d_seccion, "puntos_imagen": d_puntos_imagen, "tarjetas": d_tarjetas,
           "cifra": d_cifra, "comparacion": d_comparacion, "linea_tiempo": d_linea_tiempo, "proceso": d_proceso, "tabla": d_tabla,
           "grafico": d_grafico, "cita": d_cita, "imagen_completa": d_imagen_completa, "mapa": d_mapa, "cierre": d_cierre}

# ---------- Normalización del contenido que escribe la IA ----------
def lista_items(v, maximo=6, largo_t=72, largo_x=280):
    out = []
    for it in (v if isinstance(v, list) else []):
        if isinstance(it, dict):
            e = {"titulo": corto(it.get("titulo") or it.get("nombre") or "", largo_t), "texto": corto(it.get("texto") or it.get("descripcion") or "", largo_x)}
            if it.get("fecha"):
                e["fecha"] = corto(it["fecha"], 24)
            if isinstance(it.get("hijos"), list):
                e["hijos"] = [corto(h, 40) for h in it["hijos"] if h][:2]
        else:
            e = {"titulo": "", "texto": corto(it, largo_x)}
        if e["titulo"] or e["texto"]:
            out.append(e)
    return out[:maximo]

def numero_de(v):
    try:
        return float(str(v).replace(",", ".").replace("%", "").strip())
    except (TypeError, ValueError):
        return None

CLAVES_ITEMS = ("items", "puntos", "puntos_clave", "puntos_principales", "contenido", "bullets", "elementos", "tarjetas", "pasos",
                "hitos", "ramas", "detalles", "ideas", "lista", "eventos", "etapas")

def frases(txt, maximo=4):
    partes = re.split(r"(?<=[.!?;])\s+|\n+|\s[•·]\s", str(txt or ""))
    return [p.strip(" -•·") for p in partes if len(p.strip(" -•·")) > 8][:maximo]

def extraer_items(raw):
    """La IA a veces llama de otra forma a la lista de ideas; se buscan los nombres más comunes."""
    for k in CLAVES_ITEMS:
        v = raw.get(k)
        if isinstance(v, list) and v:
            return v
        if isinstance(v, str) and len(v) > 12:
            return frases(v)
    return []

def tiene_contenido(d):
    return bool(d["items"] or d["texto"] or d["valor"] or d["filas"] or d["series"] or (d["izq"]["items"] and d["der"]["items"]))

def normalizar_diapositiva(raw, base):
    """Une lo planeado con lo escrito y se asegura de que el contenido sirva para el diseño."""
    d = {"layout": base.get("layout", "puntos_imagen"), "titulo": corto(raw.get("titulo") or base.get("titulo") or "", 80),
         "imagen": base.get("imagen"), "notas": corto(raw.get("notas", ""), 900), "subtitulo": corto(raw.get("subtitulo", ""), 140),
         "items": lista_items(extraer_items(raw)), "valor": corto(raw.get("valor", ""), 9), "etiqueta": corto(raw.get("etiqueta", ""), 110),
         "texto": corto(raw.get("texto", ""), 650), "autor": corto(raw.get("autor", ""), 80), "centro": corto(raw.get("centro", ""), 40),
         "fuentes": corto(raw.get("fuentes", ""), 160), "nota": corto(raw.get("nota", ""), 120), "unidad": corto(raw.get("unidad", ""), 70)}
    if d["layout"] not in DISENOS:
        d["layout"] = "puntos_imagen"
    for lado in ("izq", "der"):
        v = raw.get(lado) if isinstance(raw.get(lado), dict) else {}
        d[lado] = {"titulo": corto(v.get("titulo", ""), 40), "items": [corto(x if not isinstance(x, dict) else x.get("texto", ""), 220) for x in (v.get("items") or []) if x][:5]}
    cols = [corto(x, 40) for x in raw.get("columnas", []) if x] if isinstance(raw.get("columnas"), list) else []
    d["columnas"] = cols[:5]
    d["filas"] = [[corto(x, 70) for x in f] for f in raw.get("filas", []) if isinstance(f, list)][:6] if isinstance(raw.get("filas"), list) else []
    d["tipo"] = raw.get("tipo") if raw.get("tipo") in ("bar", "pie", "line") else "bar"
    d["categorias"] = [corto(x, 22) for x in raw.get("categorias", [])][:8] if isinstance(raw.get("categorias"), list) else []
    series = []
    for s in raw.get("series", []) if isinstance(raw.get("series"), list) else []:
        vals = [numero_de(v) for v in (s.get("valores") or [])] if isinstance(s, dict) else []
        if vals and all(v is not None for v in vals):
            series.append({"nombre": corto(s.get("nombre", "Datos"), 28), "valores": vals})
    d["series"] = series
    if not d["subtitulo"] and d["layout"] in ("seccion", "portada") and base.get("resumen"):
        f = frases(base["resumen"], 1)
        d["subtitulo"] = corto(f[0], 120) if f else ""
    if not tiene_contenido(d) and base.get("resumen"):      # si la IA no escribió nada, se usa lo que planeó el boceto
        d["items"] = [{"titulo": "", "texto": corto(f, 280)} for f in frases(base["resumen"], 5)]
    return arreglar_contenido(d)

def arreglar_contenido(d):
    """Si faltan datos para el diseño elegido, usa otro que sí funcione (nunca queda una diapositiva vacía)."""
    L, items = d["layout"], d["items"]
    ok = True
    if L == "grafico":
        n = len(d["categorias"])
        ok = n >= 2 and d["series"] and all(len(s["valores"]) == n for s in d["series"]) and not (d["tipo"] == "pie" and len(d["series"]) > 1)
        if d["tipo"] == "pie" and ok and any(v < 0 for v in d["series"][0]["valores"]):
            ok = False
    elif L == "tabla":
        ok = len(d["columnas"]) >= 2 and len(d["filas"]) >= 2
    elif L == "comparacion":
        ok = len(d["izq"]["items"]) >= 2 and len(d["der"]["items"]) >= 2 and d["izq"]["titulo"] and d["der"]["titulo"]
    elif L == "cifra":
        ok = bool(d["valor"])
    elif L == "cita":
        if not d["texto"] and items:
            d["texto"] = items[0]["texto"] or items[0]["titulo"]
        ok = bool(d["texto"])
    elif L == "linea_tiempo":
        ok = len(items) >= 3 and sum(1 for i in items if i.get("fecha")) >= len(items) - 1
    elif L in ("proceso", "mapa"):
        ok = len(items) >= 3
    elif L == "tarjetas":
        ok = len(items) >= 2
    elif L == "agenda":
        ok = len(items) >= 2
    elif L in ("portada", "seccion", "imagen_completa"):
        ok = bool(d["titulo"])
    elif L == "cierre":
        ok = True
    elif L == "puntos_imagen":
        ok = len(items) >= 1
    if not ok:
        if len(items) >= 3:
            d["layout"] = "tarjetas"
        elif items:
            d["layout"] = "puntos_imagen"
        elif d["texto"]:
            d["items"] = [{"titulo": "", "texto": d["texto"]}]
            d["layout"] = "puntos_imagen"
        elif L in ("portada", "seccion", "imagen_completa"):
            d["layout"] = L
        else:
            d["layout"] = "seccion"      # nunca se borra una diapositiva: se mantiene la cantidad pedida
    if d["layout"] == "tarjetas" and len(d["items"]) < 2:
        d["layout"] = "puntos_imagen"
    if d["imagen"] is not None and d["layout"] not in LAYOUTS_CON_IMAGEN:
        d["layout"] = "puntos_imagen" if d["items"] else "imagen_completa"
    return d

def variar(slides):
    """Evita dos diseños iguales seguidos cambiando entre los que comparten contenido."""
    for i in range(1, len(slides)):
        a, b = slides[i - 1], slides[i]
        if a["layout"] == b["layout"] and b["layout"] in INTERCAMBIABLES and b.get("imagen") is None:
            for alt in INTERCAMBIABLES:
                if alt != b["layout"] and alt != "puntos_imagen" and not (alt == "proceso" and len(b["items"]) < 3):
                    nxt = slides[i + 1]["layout"] if i + 1 < len(slides) else None
                    if alt != nxt:
                        b["layout"] = alt
                        break
    return slides

# ---------- Construcción y revisión ----------
def construir_pptx(plan, estilo, imgs, modo, saltar_a_tarjetas=(), hermana="Miku"):
    t = TEMAS_PPT.get(estilo) or TEMAS_PPT["Profesional"]
    prs = Presentation()
    prs.slide_width, prs.slide_height = Inches(ANCHO), Inches(ALTO)
    prs.core_properties.title = plan["titulo"]
    prs.core_properties.author = "Quintillizas AI"
    slides = [dict(s) for s in plan["diapositivas"]]
    for i in saltar_a_tarjetas:
        if i < len(slides) and slides[i]["items"] and slides[i]["layout"] not in ("portada", "cierre", "seccion"):
            slides[i]["layout"] = "tarjetas" if len(slides[i]["items"]) >= 2 else "puntos_imagen"
    proporcion = {}
    for k, b in imgs.items():
        try:
            w, h = Image.open(BytesIO(b)).size
            proporcion[k] = w / h
        except Exception:
            pass
    c = SimpleNamespace(prs=prs, t=t, imgs=imgs, modo=modo, proporcion=proporcion, titulo_pres=corto(plan["titulo"], 70), sec=0, n=0,
                        nombres={im["id"]: im["nombre"] for im in plan.get("imagenes", [])}, recortes=[], slide=None, hero=False, hermana=hermana)
    for i, d in enumerate(slides):
        c.n = i + 1
        DISENOS[d["layout"]](c, d)
        if d.get("notas"):
            c.slide.notes_slide.notes_text_frame.text = d["notas"]
    buf = BytesIO()
    prs.save(buf)
    return buf.getvalue(), prs

def revisar_pptx(prs):
    """Busca textos fuera de la hoja o encimados. Devuelve [(número de diapositiva, problema)]."""
    problemas = []
    W, H = prs.slide_width, prs.slide_height
    tol = Inches(0.05)
    for n, sl in enumerate(prs.slides, 1):
        cajas = []
        for sh in sl.shapes:
            if sh.name.startswith("deco"):
                continue
            x, y, w, h = sh.left, sh.top, sh.width, sh.height
            tiene = sh.has_text_frame and sh.text_frame.text.strip()
            if sh.name != "img" and (x < -tol or y < -tol or x + w > W + tol or y + h > H + tol):
                problemas.append((n, f"{sh.name} se sale de la diapositiva"))
            if sh.name.startswith("txt") and not tiene and sh.name != "txt-aux":
                problemas.append((n, f"{sh.name} está vacío"))
            if sh.name.startswith("txt") or sh.name in ("img", "tabla", "grafico"):
                cajas.append((sh.name, x, y, w, h))
        for i in range(len(cajas)):
            for j in range(i):
                a, b = cajas[i], cajas[j]
                ix = min(a[1] + a[3], b[1] + b[3]) - max(a[1], b[1])
                iy = min(a[2] + a[4], b[2] + b[4]) - max(a[2], b[2])
                if ix > Inches(0.1) and iy > Inches(0.1):
                    menor = min(a[3] * a[4], b[3] * b[4])
                    if ix * iy > 0.08 * menor and not ({a[0], b[0]} <= {"txt-pendiente", "txt-clave"}):
                        problemas.append((n, f"{a[0]} y {b[0]} se encimadas"))
    return problemas

def armar_y_revisar(plan, estilo, imgs, modo, hermana="Miku"):
    """Construye el archivo, lo revisa y corrige las diapositivas con problemas (hasta 2 pasadas)."""
    cambiar, informe = set(), []
    for _ in range(3):
        datos, prs = construir_pptx(plan, estilo, imgs, modo, cambiar, hermana)
        malas = revisar_pptx(prs)
        informe = malas
        nuevos = {n - 1 for n, _ in malas} - cambiar
        if not nuevos:
            break
        cambiar |= nuevos
    return datos, informe, len(cambiar)

# ---------- Trabajos en segundo plano ----------
JOBS = {}
JOBS_LOCK = threading.Lock()
PASOS_PLAN = [
    ("Investigar el tema y contrastar información", ""),
    ("Definir la estructura y el índice", ""),
    ("Redactar explicaciones completas por diapositiva", ""),
    ("Elegir recursos visuales y preparar el boceto", "")
]
PASOS_ARMADO = [
    ("Aplicar la plantilla y la identidad visual", ""),
    ("Distribuir imágenes y recursos gráficos", ""),
    ("Revisar textos, legibilidad y composición", ""),
    ("Generar y validar el archivo PowerPoint", "")
]
NUMEROS = {"cinco": 5, "seis": 6, "siete": 7, "ocho": 8, "nueve": 9, "diez": 10, "once": 11, "doce": 12, "trece": 13, "catorce": 14, "quince": 15,
           "dieciseis": 16, "diecisiete": 17, "dieciocho": 18, "diecinueve": 19, "veinte": 20}

def cantidad_pedida(texto):
    t = sin_tildes(texto)
    m = re.search(r"\b(\d{1,2}|" + "|".join(NUMEROS) + r")\s*(diapositivas?|slides?|laminas?|paginas?|hojas?)\b", t)
    if not m:
        m = re.search(r"\b(?:de|con|en)\s+(\d{1,2})\s+(?:diapositivas?|slides?|laminas?)", t)
    if not m:
        return None
    v = m.group(1)
    n = int(v) if v.isdigit() else NUMEROS[v]
    return max(2, min(MAX_DIAPOSITIVAS, n))

def modo_imagenes_pedido(texto):
    """'sin' si pide solo texto, 'con' si pide imágenes, None si no dijo nada (entonces se le pregunta)."""
    t = sin_tildes(texto)
    if re.search(r"\b(solo|pura|puro|unicamente|solamente)\s+(de\s+)?(texto|letras?|palabras)\b|\b(texto|letras?)\s+(solamente|nomas|no mas)\b|"
                 r"\bsin\s+(ninguna\s+)?(imagenes|imagen|fotos?|fotografias|dibujos|ilustraciones)\b|"
                 r"\bno\s+(quiero|uses|pongas|necesito|lleves?|incluyas|le pongas|me pidas)\s+(ninguna\s+|nada de\s+)?(imagenes|imagen|fotos?)\b", t):
        return "sin"
    if re.search(r"\b(con|incluye|incluyendo|incluir|que tenga|que lleve|llevar)\s+(las\s+|mis\s+|unas\s+)?(imagenes|imagen|fotos?|fotografias|ilustraciones)\b", t):
        return "con"
    return None

def estilo_pedido(texto):
    t = sin_tildes(texto)
    for nombre in TEMAS_PPT:
        if re.search(r"\b" + sin_tildes(nombre)[:-1] + r"[oae]s?\b", t) and re.search(r"estilo|plantilla|dise|tema visual|look|formato|colores", t):
            return nombre
    return None

def tema_de(texto):
    t = re.sub(r"\b(hazme|haz|crea|creame|genera|generame|prepara|preparame|elabora|armame|arma|dise[ñn]a|necesito|quiero|puedes|me haces|por favor)\b", " ", texto, flags=re.IGNORECASE)
    t = re.sub(r"\b(una|un|la|el|mi|de|en|con|para)?\s*(presentaci[oó]n(es)?|diapositivas?|power\s*point|powerpoint|pptx|slides?|l[aá]minas?)\b", " ", t, flags=re.IGNORECASE)
    t = re.sub(r"\b(\d{1,2}|" + "|".join(NUMEROS) + r")\s*(diapositivas?|slides?|l[aá]minas?)?", " ", t, flags=re.IGNORECASE)
    t = re.sub(r"\b(solo|pura|puro|solamente)\s+(de\s+)?(texto|letras?|palabras)\b|\bsin\s+(ninguna\s+)?(im[aá]genes|imagen|fotos?)\b|\bcon\s+(im[aá]genes|fotos?)\b|\b(en|con)\s+estilo\s+\w+", " ", t, flags=re.IGNORECASE)
    t = re.sub(r"^\W*(sobre|acerca de|del?|que hable de|que trate de|con el tema)\b", " ", t.strip(), flags=re.IGNORECASE)
    return re.sub(r"\s+", " ", t).strip(" ,.:;¿?¡!") or texto.strip()

def json_de(texto):
    if not texto:
        return None
    t = re.sub(r"```(?:json)?", "", texto)
    i, j = t.find("{"), t.rfind("}")
    if i < 0 or j <= i:
        return None
    t = t[i:j + 1]
    for intento in (t, re.sub(r",\s*([}\]])", r"\1", t)):
        try:
            return json.loads(intento)
        except ValueError:
            continue
    return None

class Presupuesto:
    """Cuenta los tokens gastados en el último minuto para no pasar el límite gratis de Groq."""
    def __init__(self):
        self.reg = collections.deque()
        self.lock = threading.Lock()

    def espera(self, tokens):
        with self.lock:
            ahora = time.time()
            while self.reg and ahora - self.reg[0][0] > 60:
                self.reg.popleft()
            usado, falta = sum(x[1] for x in self.reg), 0
            for t0, tk in self.reg:
                if usado + tokens <= PRES_TPM:
                    break
                falta = max(falta, 60 - (ahora - t0) + 0.5)
                usado -= tk
            return min(falta, 60)

    def anota(self, tokens):
        with self.lock:
            self.reg.append((time.time(), tokens))

PRESUPUESTO = Presupuesto()

def estimar_tiempo_plan(cantidad, peticion):
    """Estimación conservadora única según extensión y complejidad solicitada."""
    n = cantidad or 10
    t = sin_tildes(peticion).lower()
    extra = 75 if any(k in t for k in ("investigacion", "comparacion", "analisis", "impacto", "historia", "cientifico", "estadistica")) else 35
    return int(105 + 24 * n + 22 * math.ceil(n / 4) + extra)

def estimar_tiempo_armado(diapos, imagenes):
    """Una estimación fija para maquetar, renderizar y validar todas las diapositivas."""
    return int(55 + 11 * diapos + 5 * imagenes)

def poner_eta(job, segundos, mensaje=None):
    """Fija una sola estimación por fase. Las llamadas internas no reinician el contador."""
    if not job.get("eta_fijada"):
        job["eta_inicio"] = time.time()
        job["eta_duracion"] = max(1, int(segundos))
        job["eta_fin"] = job["eta_inicio"] + job["eta_duracion"]
        job["eta_fijada"] = True
    if mensaje is not None:
        job["mensaje"] = mensaje

def paso(job, i, estado):
    job["pasos"][i]["estado"] = estado

def llamar_ia(job, mensajes, max_tokens, temperatura=0.5):
    """Llama a Groq esperando si hace falta; actualiza el tiempo estimado si hay que esperar."""
    if cliente is None:
        raise RuntimeError('Falta configurar GROQ_API_KEY en las variables de entorno.')
    estimado = sum(len(m["content"]) for m in mensajes) // 3 + int(max_tokens * 0.7)
    for intento in range(4):
        espera = PRESUPUESTO.espera(estimado)
        if espera > 0.5:
            job["mensaje"] = "Estoy esperando disponibilidad del servicio para continuar con la misma estimación inicial."
            time.sleep(espera)
        try:
            ini = time.time()
            comp = cliente.chat.completions.create(model="openai/gpt-oss-120b", messages=mensajes, temperature=temperatura,
                                                   max_tokens=max_tokens, reasoning_effort="low")
            usado = getattr(getattr(comp, "usage", None), "total_tokens", None) or estimado
            PRESUPUESTO.anota(usado)
            job["dur_llamada"] = time.time() - ini
            return comp.choices[0].message.content or ""
        except Exception as e:
            if getattr(e, "status_code", None) == 429 and intento < 3:
                job["mensaje"] = "El servicio está ocupado; sigo trabajando sin reiniciar el temporizador."
                PRESUPUESTO.anota(PRES_TPM)
                time.sleep(25)
                continue
            raise
    return ""

ESQUEMA_PROMPT = """Eres un equipo profesional de diseñadores de presentaciones. Planifica la presentación que pide el usuario.
Responde SOLO con JSON válido, sin texto extra:
{"titulo":"título atractivo (máx. 8 palabras)","subtitulo":"frase corta","estilo":"%(estilos)s",
 "imagenes":[{"id":1,"nombre":"búsqueda concreta para Google Imágenes","descripcion":"qué debe mostrar la imagen","orientacion":"horizontal|vertical"}],
 "diapositivas":[{"n":1,"layout":"portada","titulo":"...","resumen":"qué va en la diapositiva, con detalles suficientes","imagen":1}]}
Diseños disponibles (layout): portada, agenda, seccion, puntos_imagen, tarjetas, cifra, comparacion, linea_tiempo, proceso, tabla, grafico, cita, imagen_completa, mapa, cierre.
Reglas:
- La primera es "portada" y la última "cierre". %(cantidad)s
- Incluye EXACTAMENTE UNA diapositiva "agenda", inmediatamente después de la portada. La agenda enumera los apartados reales de la presentación, no repite la portada ni el cierre.
- No uses "agenda" en ninguna otra diapositiva. No uses "seccion" como separador vacío. Las diapositivas entre agenda y cierre son desarrollo y deben explicar contenido.
- Para un tema académico normal, planifica al menos 5 diapositivas de desarrollo si el usuario no indicó cantidad. No crees diapositivas de relleno ni repitas ideas.
- Cada resumen de diapositiva de desarrollo debe describir 3-5 ideas concretas y ocupar aproximadamente 55-90 palabras. %(cantidad)s
- Varía los diseños: no repitas el mismo dos veces seguidas y no uses "puntos_imagen" más de la mitad de las veces.
- Usa "grafico", "tabla" o "cifra" SOLO si la información de internet trae cifras reales para ellos. Nunca inventes datos.
- "linea_tiempo" solo si hay fechas o etapas ordenadas; "proceso" para pasos; "comparacion" para dos cosas opuestas; "mapa" para un concepto con 3 a 6 partes.
- %(regla_img)s
- Elige "estilo" entre: %(estilos)s, el que mejor combine con el tema.
- Los títulos son cortos (máx. 7 palabras)."""

CONTENIDO_PROMPT = """Eres un investigador académico y diseñador editorial de presentaciones. Redacta contenido sustancial, correcto y útil para exponer. NO conviertas cada diapositiva en frases superficiales: cada diapositiva de desarrollo debe explicar la idea principal con información concreta, contexto, características, funcionamiento, causas, consecuencias, aplicaciones o ejemplos, según corresponda.
Usa exclusivamente los hechos respaldados por la investigación suministrada y conocimiento general fiable; no inventes cifras, fechas, citas ni fuentes. Si la investigación no respalda una cifra, no la inventes.
Responde SOLO con JSON: {"diapositivas":[{...},{...}]}, un objeto por diapositiva y en el mismo orden. Cada objeto debe incluir "n", "titulo", "notas" (guion para exponer de 2-4 frases, 45-75 palabras) y campos del diseño:
- portada / imagen_completa / seccion: "subtitulo" (frase clara)
- agenda: "items":[{"titulo":"tema"}] (todos los apartados principales)
- puntos_imagen: "items":[{"titulo":"concepto clave","texto":"explicación sustancial de 35-50 palabras"}] (3-4 elementos)
- tarjetas / proceso: "items":[{"titulo":"concepto","texto":"explicación de 35-50 palabras con qué es, cómo funciona y por qué importa"}] (3-5 elementos)
- cifra: usar solo dato real documentado; incluir "valor","etiqueta" y 2-3 elementos explicativos.
- comparacion: "izq":{"titulo":"..","items":["explicación concreta de 25-40 palabras","..",".."]},"der":{"titulo":"..","items":["explicación concreta de 25-40 palabras","..",".."]}
- linea_tiempo: "items":[{"fecha":"año o etapa","titulo":"hecho","texto":"importancia o consecuencia"}] (3-6)
- tabla: "columnas":["..",".."],"filas":[["..",".."]] (máx. 4 columnas y 5 filas; celdas informativas)
- grafico: "tipo":"bar|pie|line","categorias":[".."],"series":[{"nombre":"..","valores":[números reales]}],"unidad":"unidad y fuente", "items":[{"texto":"interpretación del dato"}]
- cita: solo cita verificable, "texto","autor" y "contexto"
- mapa: "centro":"concepto","items":[{"titulo":"rama","hijos":["explicación concreta","detalle" ]}] (3-6 ramas)
- cierre: "items":[{"titulo":"idea clave","texto":"conclusión concreta"}] (3-4), "fuentes":"fuentes consultadas"
CRITERIO DE CALIDAD OBLIGATORIO: cada diapositiva de desarrollo debe tener 3-5 ideas sustanciales, con 35-50 palabras por idea cuando el diseño lo permita. Explica mecanismos, causas, consecuencias, criterios técnicos, ejemplos concretos, aplicaciones y limitaciones. Evita definiciones obvias o frases como "es importante porque ayuda" sin explicar cómo y por qué. No repitas información entre diapositivas. Usa el espacio de forma equilibrada: no dejes grandes zonas vacías, no pongas solo tres frases en tarjetas pequeñas y no reduzcas el contenido a palabras sueltas. Cada diapositiva de desarrollo debe incluir un elemento visual explicativo (diagrama, proceso, comparación, tabla, cronología, mapa conceptual o gráfico con cifras verificadas). No inventes estadísticas: si no hay datos fiables, usa un diagrama conceptual. El índice solo enumera los apartados; no lo conviertas en otra diapositiva de contenido. La portada, el único índice y el cierre pueden ser más limpios."""

def investigar(job, tema):
    textos = []
    consultas = (
        tema,
        tema + " explicación características funcionamiento",
        tema + " aplicaciones ejemplos casos prácticos",
        tema + " ventajas desventajas problemas soluciones",
        tema + " datos estadísticas fuentes oficiales",
        tema + " fuente oficial universidad organismo técnico investigación"
    )
    for q in consultas:
        try:
            for r in DDGS().text(q, max_results=6):
                titulo = (r.get('title') or '').strip()
                cuerpo = (r.get('body') or '').strip()
                if titulo or cuerpo:
                    textos.append(f"- {titulo}: {cuerpo}")
        except Exception:
            continue
        if sum(len(x) for x in textos) > 12000:
            break
    vistos, limpios = set(), []
    for x in textos:
        if x[:60] not in vistos:
            vistos.add(x[:60])
            limpios.append(x)
    return "\n".join(limpios)[:12000]

def planear_trabajo(job):
    try:
        peticion, n_pedido, hermana = job["peticion"], job["cantidad"], job["hermana"]
        tema = tema_de(peticion)
        job["tema"] = tema
        poner_eta(job, 20 + 12 * math.ceil((n_pedido or 10) / 5), "Investigando…")
        paso(job, 0, "activo")
        info = investigar(job, tema)
        paso(job, 0, "hecho")
        sin_web = len(info) < 200
        paso(job, 1, "activo")
        estilos = ", ".join(TEMAS_PPT)
        if n_pedido:
            cant = f"Debe tener EXACTAMENTE {n_pedido} diapositivas (ni una más, ni una menos)."
            minimg, maximg = 2, max(3, min(10, n_pedido // 2 + 1))
        else:
            cant = "El usuario no dijo cuántas: decide tú entre 7 y 16 según la complejidad del tema (hasta 20 si es muy amplio)."
            minimg, maximg = 4, 9
        con_img = job["con_imagenes"]
        if con_img:
            regla_img = (f"Imágenes: pide entre {minimg} y {maximg} en total, solo en diapositivas con layout portada, puntos_imagen o imagen_completa. Cada imagen se usa en UNA diapositiva. "
                         "El nombre debe ser una búsqueda concreta y fácil de encontrar (ej.: \"Toma de la Bastilla 1789 pintura\"). Si un tema no necesita fotos, pide menos.")
        else:
            regla_img = ("El usuario NO quiere imágenes: \"imagenes\" debe ser [] y todas las diapositivas llevan \"imagen\":null. No uses los diseños puntos_imagen ni imagen_completa. "
                         "Aprovecha tarjetas, cifra, comparacion, proceso, linea_tiempo, mapa, tabla y grafico (estos dos solo con datos reales) para que se vea atractiva solo con texto y elementos gráficos.")
        sistema = ESQUEMA_PROMPT % dict(estilos=estilos, cantidad=cant, regla_img=regla_img)
        extra = ("\nNo hay información de internet: no uses grafico, tabla ni cifra, y no inventes datos." if sin_web else "")
        esquema = None
        for intento in range(2):
            salida = llamar_ia(job, [{"role": "system", "content": sistema + extra},
                                     {"role": "system", "content": "Información de internet:\n" + (info or "(no disponible)")},
                                     {"role": "user", "content": peticion + ("" if not intento else "\nRESPONDE SOLO CON EL JSON y respeta la cantidad pedida.")}],
                               2600, 0.5)
            esquema = json_de(salida)
            if esquema and isinstance(esquema.get("diapositivas"), list) and len(esquema["diapositivas"]) >= 2:
                if not n_pedido or len(esquema["diapositivas"]) == n_pedido:
                    break
        if not esquema or not isinstance(esquema.get("diapositivas"), list) or len(esquema["diapositivas"]) < 2:
            raise ValueError("La IA no devolvió un boceto válido.")
        base = esquema["diapositivas"][:MAX_DIAPOSITIVAS]
        if n_pedido and len(base) > n_pedido:
            base = base[:n_pedido]
        if n_pedido and len(base) < n_pedido:
            raise ValueError(f"La IA no pudo desarrollar las {n_pedido} diapositivas solicitadas. No generaré una presentación rellenada con páginas repetidas.")
        paso(job, 1, "hecho")
        # imágenes: cada una en una sola diapositiva que admita imagen
        imagenes_in = {}
        for im in (esquema.get("imagenes") or []) if job["con_imagenes"] else []:
            if isinstance(im, dict) and im.get("id") is not None:
                imagenes_in[str(im["id"])] = im
        plan_slides, usadas = [], {}
        for i, b in enumerate(base):
            lay = b.get("layout") if b.get("layout") in DISENOS else "puntos_imagen"
            iid = str(b.get("imagen")) if b.get("imagen") not in (None, "", "null") else None
            if iid is not None and (iid not in imagenes_in or iid in usadas):
                iid = None
            if i == 0:
                lay = "portada"
            elif i == 1 and len(base) >= 4:
                lay = "agenda"
            elif i == len(base) - 1:
                lay = "cierre"
            elif lay in ("portada", "cierre", "agenda", "seccion"):
                lay = "tarjetas"
            if not job["con_imagenes"] and lay in ("puntos_imagen", "imagen_completa"):
                lay = "tarjetas"
            if iid is not None and lay not in LAYOUTS_CON_IMAGEN:
                if lay == "agenda":
                    iid = None
                else:
                    lay = "puntos_imagen"
            if iid is not None:
                usadas[iid] = i + 1
            plan_slides.append({"layout": lay, "titulo": corto(b.get("titulo", ""), 80), "resumen": corto(b.get("resumen", ""), 520), "imagen_orig": iid})
        # contenido por bloques para no pasar el límite de tokens
        paso(job, 2, "activo")
        bloques = [plan_slides[i:i + 4] for i in range(0, len(plan_slides), 4)]
        promedio = job.get("dur_llamada", 14)
        job["mensaje"] = "Estoy desarrollando el contenido completo de cada diapositiva."
        escritas = {}
        for k, blq in enumerate(bloques):
            ini = k * 4
            pedido = [{"n": ini + j + 1, "layout": s["layout"], "titulo": s["titulo"], "resumen": s["resumen"]} for j, s in enumerate(blq)]
            data = None
            for intento in range(2):
                salida = llamar_ia(job, [{"role": "system", "content": CONTENIDO_PROMPT},
                                         {"role": "system", "content": "Tema: " + tema + "\nTítulo de la presentación: " + corto(esquema.get("titulo", tema), 80) + "\nInvestigación:\n" + (info or "(sin internet: usa solo lo que sabes con seguridad y no des cifras)")},
                                         {"role": "user", "content": json.dumps(pedido, ensure_ascii=False)}], 3500, 0.45)
                data = json_de(salida)
                if data and isinstance(data.get("diapositivas"), list):
                    break
                app.logger.warning("Contenido de presentación no válido (intento %s): %r", intento + 1, (salida or "")[:300])
            for j, s in enumerate(blq):
                crudo = {}
                if data:
                    lista_d = data["diapositivas"]
                    crudo = next((x for x in lista_d if isinstance(x, dict) and x.get("n") == ini + j + 1), None) or (lista_d[j] if j < len(lista_d) and isinstance(lista_d[j], dict) else {})
                escritas[ini + j] = crudo
            restantes = len(bloques) - k - 1
            job["mensaje"] = f"Contenido desarrollado: {min(len(plan_slides), ini + len(blq))} de {len(plan_slides)} diapositivas."
        # segunda oportunidad para las diapositivas que quedaron sin contenido
        vacias = []
        for i, s in enumerate(plan_slides):
            if s["layout"] in ("portada", "cierre", "agenda"):
                continue
            prueba = normalizar_diapositiva(escritas.get(i, {}), {"layout": s["layout"], "titulo": s["titulo"], "imagen": None, "resumen": s["resumen"]})
            palabras = sum(len((it.get("texto") or it.get("titulo") or "").split()) for it in prueba["items"])
            if not tiene_contenido(prueba) or len(prueba["items"]) < 3 or palabras < 75:
                vacias.append(i)
        for k in range(0, len(vacias), 2):
            grupo = vacias[k:k + 2]
            pedido = [{"n": i + 1, "layout": plan_slides[i]["layout"], "titulo": plan_slides[i]["titulo"], "resumen": plan_slides[i]["resumen"]} for i in grupo]
            job["mensaje"] = "Estoy ampliando y revisando las diapositivas que necesitan más contenido."
            salida = llamar_ia(job, [{"role": "system", "content": CONTENIDO_PROMPT},
                                     {"role": "system", "content": "Tema: " + tema + "\nInvestigación:\n" + (info or "(sin internet)")},
                                     {"role": "user", "content": json.dumps(pedido, ensure_ascii=False) + "\nReescribe cada diapositiva con 3-5 ideas sustanciales, sin repetir, 35-50 palabras por idea cuando el diseño lo permita."}], 3200, 0.4)
            data = json_de(salida)
            if data and isinstance(data.get("diapositivas"), list):
                for j, i in enumerate(grupo):
                    nuevo = next((x for x in data["diapositivas"] if isinstance(x, dict) and x.get("n") == i + 1), None) or (data["diapositivas"][j] if j < len(data["diapositivas"]) and isinstance(data["diapositivas"][j], dict) else None)
                    if nuevo:
                        escritas[i] = nuevo
            else:
                app.logger.warning("Segundo intento sin JSON válido: %r", (salida or "")[:300])
        paso(job, 2, "hecho")
        paso(job, 3, "activo")
        final = []
        for i, s in enumerate(plan_slides):
            d = normalizar_diapositiva(escritas.get(i, {}) | {"titulo": escritas.get(i, {}).get("titulo") or s["titulo"]}, {"layout": s["layout"], "titulo": s["titulo"], "imagen": s["imagen_orig"], "resumen": s["resumen"]})
            if not d["notas"]:
                d["notas"] = s["resumen"]
            final.append(d)
        if len(final) < 2:
            raise ValueError("No se pudo redactar el contenido.")
        for num, diap in enumerate(final[1:-1], start=2):
            if num == 2 or diap.get("layout") == "agenda":
                continue
            if diap.get("layout") in ("tarjetas", "proceso", "mapa", "puntos_imagen"):
                palabras = sum(len((it.get("texto") or it.get("titulo") or "").split()) for it in diap.get("items", []))
                if len(diap.get("items", [])) < 3 or palabras < 75:
                    raise ValueError(f"La diapositiva {num} no alcanzó el contenido mínimo de calidad. Se detuvo la entrega para evitar una página vacía o superficial.")
            elif not tiene_contenido(diap):
                raise ValueError(f"La diapositiva {num} quedó sin contenido suficiente. Se detuvo la entrega para evitar una página vacía.")
        final[0]["layout"] = "portada"
        # Solo existe un índice, construido desde los títulos reales del desarrollo.
        indices = [i for i, d in enumerate(final) if d.get("layout") == "agenda"]
        if len(final) >= 4:
            agenda_idx = 1
            apartados = [d for d in final[2:-1] if d.get("titulo")]
            final[agenda_idx]["layout"] = "agenda"
            final[agenda_idx]["titulo"] = "Contenido"
            final[agenda_idx]["items"] = [{"titulo": corto(d["titulo"], 58), "texto": ""} for d in apartados[:7]]
            for i, d in enumerate(final):
                if i not in (0, agenda_idx, len(final) - 1) and d.get("layout") in ("agenda", "seccion", "portada", "cierre"):
                    d["layout"] = "tarjetas" if len(d.get("items", [])) >= 2 else "puntos_imagen"
        else:
            for i in indices:
                if i != 1:
                    final[i]["layout"] = "tarjetas"
        if final[-1]["layout"] == "cierre" and not final[-1]["items"]:     # el cierre siempre repasa las ideas principales
            previos = [d for d in final[1:-1] if d["layout"] not in ("seccion", "agenda")][:4]
            final[-1]["items"] = [{"titulo": corto(d["titulo"], 40), "texto": ""} for d in previos] or [{"titulo": "Gracias por su atención", "texto": ""}]
        final[0]["titulo"] = corto(esquema.get("titulo") or final[0]["titulo"], 80)
        final[0]["subtitulo"] = final[0]["subtitulo"] or corto(esquema.get("subtitulo", ""), 140)
        if not job["con_imagenes"]:      # sin imágenes: nada de paneles de relleno, solo texto y elementos gráficos
            for d in final:
                d["imagen"] = None
                if d["layout"] == "puntos_imagen" and len(d["items"]) >= 2:
                    d["layout"] = "tarjetas"
        final = variar(final)
        # numera las imágenes en orden de aparición
        slots, nuevo_id = [], 0
        for n, d in enumerate(final, 1):
            if d.get("imagen") is not None:
                nuevo_id += 1
                orig = imagenes_in[d["imagen"]]
                slots.append({"id": nuevo_id, "nombre": corto(orig.get("nombre") or d["titulo"], 90), "descripcion": corto(orig.get("descripcion", ""), 150),
                              "orientacion": "vertical" if str(orig.get("orientacion", "")).lower().startswith("v") else "horizontal", "diapositiva": n})
                d["imagen"] = nuevo_id
        estilo = job.get("estilo_pedido") or (esquema.get("estilo") if esquema.get("estilo") in TEMAS_PPT else "Profesional")
        paso(job, 3, "hecho")
        job["plan"] = {"titulo": final[0]["titulo"], "estilo": estilo, "diapositivas": final, "imagenes": slots, "sin_imagenes": not job["con_imagenes"]}
        job["estado"] = "esperando_imagenes"
        poner_eta(job, 0, "Listo el boceto")
    except Exception as e:
        app.logger.exception("Error planeando la presentación")
        job["estado"] = "error"
        if getattr(e, "status_code", None) == 429:
            job["error"] = "La IA está muy ocupada ahora. Espera un minuto e inténtalo otra vez. 💙"
        else:
            job["error"] = "No pude armar el boceto de la presentación. Inténtalo otra vez, por favor. 💙"

def ajustar_cantidad(base, n):
    base = list(base)
    while len(base) > n:
        idx = next((i for i, b in enumerate(base[1:-1], 1) if b.get("layout") in ("seccion", "agenda", "cita")), None)
        base.pop(idx if idx is not None else len(base) - 2)
    while len(base) < n:
        titulos = [b.get("titulo", "") for b in base[1:-1]][:4]
        base.insert(len(base) - 1, {"layout": "tarjetas", "titulo": "Ideas clave", "resumen": "Repaso de las ideas principales: " + "; ".join(titulos), "imagen": None})
    return base

def guardar_imagen(archivo):
    """Valida y reduce la imagen subida. Devuelve bytes JPEG o None."""
    try:
        datos = archivo.read()
        if not datos or len(datos) > 8 * 1024 * 1024:
            return None
        im = Image.open(BytesIO(datos))
        im.verify()
        im = Image.open(BytesIO(datos))
        if im.format not in ("JPEG", "PNG", "WEBP", "GIF", "BMP"):
            return None
        im = im.convert("RGBA")
        fondo_b = Image.new("RGB", im.size, (255, 255, 255))
        fondo_b.paste(im, mask=im.split()[3])
        fondo_b.thumbnail((1920, 1920))
        if min(fondo_b.size) < 80:
            return None
        out = BytesIO()
        fondo_b.save(out, "JPEG", quality=86)
        return out.getvalue()
    except Exception:
        return None

def armar_trabajo(job, estilo, imgs, modo):
    try:
        job["mensaje"] = "Estoy construyendo y revisando el archivo PowerPoint."
        paso(job, 0, "activo")
        time.sleep(0.4)
        paso(job, 0, "hecho")
        paso(job, 1, "activo")
        time.sleep(0.4)
        paso(job, 1, "hecho")
        paso(job, 2, "activo")
        datos, problemas, corregidas = armar_y_revisar(job["plan"], estilo, imgs, modo, job.get("hermana", "Miku"))
        paso(job, 2, "hecho")
        paso(job, 3, "activo")
        job["archivo"] = datos
        job["revision"] = {"problemas": len(problemas), "corregidas": corregidas, "total": len(job["plan"]["diapositivas"]),
                           "con_imagen": sum(1 for d in job["plan"]["diapositivas"] if d.get("imagen") in imgs),
                           "pendientes": sum(1 for im in job["plan"]["imagenes"] if im["id"] not in imgs)}
        paso(job, 3, "hecho")
        job["estilo_final"] = estilo
        job["estado"] = "listo"
        poner_eta(job, 0, "¡Listo!")
    except Exception:
        app.logger.exception("Error armando la presentación")
        job["estado"] = "error"
        job["error"] = "No pude armar el archivo de PowerPoint. Inténtalo otra vez, por favor. 💙"

def limpiar_trabajos():
    ahora = time.time()
    with JOBS_LOCK:
        for k in [k for k, j in JOBS.items() if ahora - j["creado"] > 3600]:
            del JOBS[k]

def trabajo_de(jid):
    j = JOBS.get(jid)
    if not j or j["uid"] != session.get("user_id"):
        return None
    return j

@app.route('/presentacion/planear', methods=['POST'])
@limiter.limit("6 per hour")
def pres_planear():
    if 'user_id' not in session:
        return jsonify({"error": "Debes iniciar sesión."})
    if not PPTX_OK:
        return jsonify({"error": "Falta instalar python-pptx y Pillow. Agrégalos a requirements.txt y vuelve a desplegar. 💙"})
    datos = request.get_json(silent=True) or {}
    mensaje = str(datos.get("mensaje", "")).strip()[:1500]
    hermana = datos.get("hermana") if datos.get("hermana") in HERMANAS_VALIDAS else "Miku"
    if not mensaje:
        return jsonify({"error": "Dime de qué quieres la presentación. 💙"})
    if es_riesgo_autolesion(mensaje) or es_contenido_inapropiado(mensaje):
        return jsonify({"error": "Lo siento, no puedo ayudar con ese tema. ¿Hacemos una presentación de otro tema? 💙"})
    modo_img = datos.get("imagenes") if datos.get("imagenes") in ("con", "sin") else modo_imagenes_pedido(mensaje)
    if modo_img is None:       # el usuario no dijo nada: se le pregunta, la IA no decide por su cuenta
        return jsonify({"preguntar": "imagenes"})
    limpiar_trabajos()
    with JOBS_LOCK:
        activos = [j for j in JOBS.values() if j["estado"] in ("planeando", "creando")]
        if any(j["uid"] == session["user_id"] for j in activos):
            return jsonify({"error": "Ya estoy preparando una presentación para ti. Espera a que termine. 💙"})
        if len(activos) >= 4 or len(JOBS) >= 25:
            return jsonify({"error": "Hay muchas presentaciones en proceso. Inténtalo en un minuto. 💙"})
        jid = uuid.uuid4().hex[:16]
        job = {"id": jid, "uid": session["user_id"], "creado": time.time(), "estado": "planeando", "peticion": mensaje, "cantidad": cantidad_pedida(mensaje),
               "hermana": hermana, "con_imagenes": modo_img == "con", "estilo_pedido": estilo_pedido(mensaje), "pasos": [{"nombre": n, "hermana": hermana, "estado": "espera"} for n, _ in PASOS_PLAN],
               "eta_fin": time.time() + estimar_tiempo_plan(cantidad_pedida(mensaje), mensaje), "eta_inicio": time.time(),
               "eta_duracion": estimar_tiempo_plan(cantidad_pedida(mensaje), mensaje), "eta_fijada": True,
               "mensaje": "Voy a investigar, estructurar y redactar la presentación con cuidado.", "plan": None, "error": None, "archivo": None}
        JOBS[jid] = job
    threading.Thread(target=planear_trabajo, args=(job,), daemon=True).start()
    return jsonify({"id": jid})

@app.route('/presentacion/estado/<jid>')
@limiter.exempt
def pres_estado(jid):
    j = trabajo_de(jid)
    if not j:
        return jsonify({"estado": "error", "error": "No encuentro esa presentación (puede haber pasado mucho tiempo). Pídela otra vez. 💙"})
    r = {"estado": j["estado"], "pasos": j["pasos"], "eta": round(max(0, j["eta_fin"] - time.time()), 1), "mensaje": j["mensaje"], "cantidad": j["cantidad"]}
    if j["estado"] == "esperando_imagenes":
        p = j["plan"]
        r["plan"] = {"titulo": p["titulo"], "estilo": p["estilo"], "imagenes": p["imagenes"], "sin_imagenes": p.get("sin_imagenes", False), "estilos": list(TEMAS_PPT),
                     "diapositivas": [{"n": i + 1, "layout": d["layout"], "titulo": d["titulo"]} for i, d in enumerate(p["diapositivas"])]}
    if j["estado"] == "listo":
        r["revision"] = j["revision"]
        r["titulo"] = j["plan"]["titulo"]
        r["estilo"] = j["estilo_final"]
        r["total"] = len(j["plan"]["diapositivas"])
    if j["estado"] == "error":
        r["error"] = j["error"]
    return jsonify(r)

@app.route('/presentacion/crear/<jid>', methods=['POST'])
@limiter.limit("20 per hour")
def pres_crear(jid):
    j = trabajo_de(jid)
    if not j or j["estado"] not in ("esperando_imagenes", "listo", "error") or not j.get("plan"):
        return jsonify({"error": "Esa presentación ya no está disponible. Pídela otra vez. 💙"})
    modo = "sin" if (request.form.get("modo") == "sin" or j["plan"].get("sin_imagenes")) else "con"
    estilo = request.form.get("estilo") if request.form.get("estilo") in TEMAS_PPT else j["plan"]["estilo"]
    imgs, rechazadas = {}, []
    if modo == "con":
        for im in j["plan"]["imagenes"]:
            f = request.files.get(f"img_{im['id']}")
            if f and f.filename:
                datos = guardar_imagen(f)
                if datos:
                    imgs[im["id"]] = datos
                else:
                    rechazadas.append(im["id"])
    j["estado"] = "creando"
    hermana_activa = j.get("hermana", "Miku")
    j["pasos"] = [{"nombre": n, "hermana": hermana_activa, "estado": "espera"} for n, _ in PASOS_ARMADO]
    # Una estimación fija para la fase de construcción; no se recalcula en cada consulta.
    duracion_armado = estimar_tiempo_armado(len(j["plan"]["diapositivas"]), len(imgs))
    j["eta_inicio"] = time.time()
    j["eta_duracion"] = duracion_armado
    j["eta_fin"] = j["eta_inicio"] + duracion_armado
    j["eta_fijada"] = True
    j["mensaje"] = f"{hermana_activa} está aplicando el diseño, colocando los recursos visuales y revisando las diapositivas."
    j["archivo"] = None
    threading.Thread(target=armar_trabajo, args=(j, estilo, imgs, modo), daemon=True).start()
    return jsonify({"ok": True, "rechazadas": rechazadas})

@app.route('/presentacion/descargar/<jid>')
def pres_descargar(jid):
    j = trabajo_de(jid)
    if not j or not j.get("archivo"):
        return "La presentación ya no está disponible. Pídela otra vez.", 404
    nombre = re.sub(r"[^\w\- ]", "", j["plan"]["titulo"]).strip().replace(" ", "_")[:60] or "presentacion"
    return send_file(BytesIO(j["archivo"]), as_attachment=True, download_name=f"{nombre}.pptx",
                     mimetype="application/vnd.openxmlformats-officedocument.presentationml.presentation")


@app.errorhandler(413)
def archivo_muy_grande(e):
    return jsonify({"error": "El archivo es demasiado grande (máximo 30 MB).", "respuesta": "El archivo es demasiado grande (máximo 30 MB). 💙"}), 413

@app.errorhandler(429)
def ratelimit_handler(e):
    if request.path in ['/responder', '/admin/responder_dev', '/admin/estado_miku']:
        return jsonify({"respuesta": "Estás enviando mensajes muy rápido. Espera unos segundos. 💙"}), 429
    elif request.path.startswith('/presentacion'):
        return jsonify({"error": "Has hecho muchas solicitudes de presentaciones. Espera un rato. 💙"}), 429
    elif request.path == '/reportar':
        return jsonify({"error": "Has enviado muchos reportes. Espera un minuto."}), 429
    else:
        return "Demasiadas peticiones. Espera un momento.", 429

# ==========================================
# NAKANO GENESIS: PERFIL, MONEDAS, QUIZ ARENA Y ACADEMY
# Persistencia local SQLite. No requiere APIs de pago.
# ==========================================
import sqlite3
from uuid import uuid4

NAKANO_DB = os.environ.get('NAKANO_DB', 'nakano_genesis.db')

def ng_db():
    con = sqlite3.connect(NAKANO_DB, timeout=20)
    con.row_factory = sqlite3.Row
    return con

def ng_init_db():
    with ng_db() as con:
        con.executescript('''
        CREATE TABLE IF NOT EXISTS ng_profiles(uid TEXT PRIMARY KEY, coins INTEGER NOT NULL DEFAULT 0, hair TEXT NOT NULL DEFAULT 'hair1', skin TEXT NOT NULL DEFAULT 'skin1', outfit TEXT NOT NULL DEFAULT 'outfit1', accessory TEXT NOT NULL DEFAULT 'none', emote TEXT NOT NULL DEFAULT 'wave', inventory TEXT NOT NULL DEFAULT '["hair1","skin1","outfit1","none","wave"]');
        CREATE TABLE IF NOT EXISTS ng_items(id TEXT PRIMARY KEY, name TEXT NOT NULL, kind TEXT NOT NULL, price INTEGER NOT NULL, value TEXT NOT NULL, emoji TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS ng_courses(id TEXT PRIMARY KEY, uid TEXT NOT NULL, subject TEXT NOT NULL, days INTEGER NOT NULL, created REAL NOT NULL, progress INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE IF NOT EXISTS ng_rooms(code TEXT PRIMARY KEY, host TEXT NOT NULL, title TEXT NOT NULL, questions TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'waiting', created REAL NOT NULL, current INTEGER NOT NULL DEFAULT 0, tie_round INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE IF NOT EXISTS ng_players(id INTEGER PRIMARY KEY AUTOINCREMENT, code TEXT NOT NULL, uid TEXT NOT NULL, name TEXT NOT NULL, score INTEGER NOT NULL DEFAULT 0, total_ms INTEGER NOT NULL DEFAULT 0, answers TEXT NOT NULL DEFAULT '[]', joined REAL NOT NULL, UNIQUE(code,uid));
        ''')
        # Tablas nuevas: exámenes, intentos y movimientos de monedas.
        con.executescript('''
        CREATE TABLE IF NOT EXISTS ng_exams(id TEXT PRIMARY KEY, uid TEXT NOT NULL, subject TEXT NOT NULL, topic TEXT NOT NULL, days INTEGER NOT NULL DEFAULT 7, seconds INTEGER NOT NULL DEFAULT 30, questions TEXT NOT NULL, created REAL NOT NULL, expires REAL NOT NULL DEFAULT 0, active INTEGER NOT NULL DEFAULT 1);
        CREATE TABLE IF NOT EXISTS ng_exam_attempts(id TEXT PRIMARY KEY, exam_id TEXT NOT NULL, uid TEXT NOT NULL, answers TEXT NOT NULL DEFAULT '[]', score INTEGER NOT NULL DEFAULT 0, total INTEGER NOT NULL DEFAULT 0, completed REAL NOT NULL, rewarded INTEGER NOT NULL DEFAULT 0, UNIQUE(exam_id,uid));
        CREATE TABLE IF NOT EXISTS ng_coin_transactions(id INTEGER PRIMARY KEY AUTOINCREMENT, uid TEXT NOT NULL, amount INTEGER NOT NULL, reason TEXT NOT NULL, reference TEXT NOT NULL, created REAL NOT NULL, UNIQUE(uid,reason,reference));
        ''')
        # Migraciones seguras para bases SQLite ya existentes.
        exam_cols = {row['name'] for row in con.execute('PRAGMA table_info(ng_exams)').fetchall()}
        if 'expires' not in exam_cols:
            con.execute('ALTER TABLE ng_exams ADD COLUMN expires REAL NOT NULL DEFAULT 0')
        profile_cols = {row['name'] for row in con.execute('PRAGMA table_info(ng_profiles)').fetchall()}
        for column in ('quiz_avatar','academy_avatar'):
            if column not in profile_cols:
                con.execute(f"ALTER TABLE ng_profiles ADD COLUMN {column} TEXT NOT NULL DEFAULT '{{}}'")
        migrations = {
            'ng_rooms': {
                'subject': "TEXT NOT NULL DEFAULT ''", 'topic': "TEXT NOT NULL DEFAULT ''",
                'max_players': 'INTEGER NOT NULL DEFAULT 12', 'seconds': 'INTEGER NOT NULL DEFAULT 20',
                'question_started': 'REAL NOT NULL DEFAULT 0', 'tie_questions': "TEXT NOT NULL DEFAULT '[]'",
                'tie_players': "TEXT NOT NULL DEFAULT '[]'", 'rewarded': 'INTEGER NOT NULL DEFAULT 0'
            },
            'ng_players': {
                'tie_answers': "TEXT NOT NULL DEFAULT '[]'", 'tie_score': 'INTEGER NOT NULL DEFAULT 0',
                'tie_ms': 'INTEGER NOT NULL DEFAULT 0'
            }
        }
        for table, columns in migrations.items():
            existing = {row['name'] for row in con.execute(f'PRAGMA table_info({table})').fetchall()}
            for column, definition in columns.items():
                if column not in existing:
                    con.execute(f'ALTER TABLE {table} ADD COLUMN {column} {definition}')
        items = [
          ('hair2','Cabello castaño','hair',35,'hair2','💇'),('hair3','Cabello azul','hair',55,'hair3','💙'),('hair4','Cabello rosa','hair',55,'hair4','🌸'),
          ('outfit2','Sudadera azul','outfit',35,'outfit2','🧥'),('outfit3','Conjunto rosa','outfit',45,'outfit3','👚'),('outfit4','Conjunto verde','outfit',45,'outfit4','👕'),('outfit5','Conjunto amarillo','outfit',55,'outfit5','🌼'),
          ('acc1','Lentes','accessory',25,'glasses','👓'),('acc2','Lazo','accessory',30,'bow','🎀'),('acc3','Broche estrella','accessory',20,'star','⭐'),
          ('emote2','Victoria alegre','emote',45,'cheer','🙌'),('emote3','Saludo especial','emote',35,'wave','👋'),('emote4','Celebración','emote',65,'jump','✨')]
        con.executemany('INSERT OR IGNORE INTO ng_items VALUES(?,?,?,?,?,?)', items)
ng_init_db()

def ng_uid():
    return str(session.get('user_id') or '')

def ng_profile(uid=None):
    uid = uid or ng_uid()
    with ng_db() as con:
        con.execute('INSERT OR IGNORE INTO ng_profiles(uid) VALUES(?)',(uid,))
        row = con.execute('SELECT * FROM ng_profiles WHERE uid=?',(uid,)).fetchone()
        return dict(row)

def ng_award(uid, amount, reason='actividad', reference=None):
    amount = int(amount)
    if amount <= 0 or not uid:
        return False
    reference = str(reference or uuid4().hex)
    with ng_db() as con:
        con.execute('BEGIN IMMEDIATE')
        con.execute('INSERT OR IGNORE INTO ng_profiles(uid) VALUES(?)', (uid,))
        cur = con.execute('INSERT OR IGNORE INTO ng_coin_transactions(uid,amount,reason,reference,created) VALUES(?,?,?,?,?)', (uid, amount, str(reason)[:60], reference[:100], time.time()))
        if cur.rowcount:
            con.execute('UPDATE ng_profiles SET coins=coins+? WHERE uid=?', (amount, uid))
            return True
    return False

NG_BASE = '''<style>
*{box-sizing:border-box}body{margin:0;background:radial-gradient(circle at top,#17345a,#071426 65%);color:#f3f7ff;font-family:Segoe UI,Arial,sans-serif;min-height:100vh}a{color:#b9dcff}button,input,select,textarea{font:inherit}button{cursor:pointer;border:1px solid #8dbce9;background:#17385d;color:white;border-radius:10px;padding:10px 14px}button:hover{background:#24517e}.wrap{max-width:1050px;margin:auto;padding:24px 16px}.top{display:flex;justify-content:space-between;align-items:center;gap:12px;flex-wrap:wrap}.panel{border:1px solid #6688ad;background:#0b1e35dd;border-radius:17px;padding:18px;margin:16px 0}.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:14px}.muted{color:#b8cbe1}.coin{color:#ffd76b}.avatar-big{width:150px;height:170px;border:1px solid #8eb6df;border-radius:22px;background:linear-gradient(#243f60,#0b1d32);display:grid;place-items:center;font-size:70px;margin:auto}.item{border:1px solid #496887;border-radius:13px;padding:12px}.item h3{margin:7px 0}.item button{width:100%;margin-top:8px}input,select,textarea{background:#07182b;color:white;border:1px solid #597999;border-radius:9px;padding:10px;width:100%;margin:5px 0}textarea{min-height:90px} .row{display:flex;gap:9px;flex-wrap:wrap;align-items:center}.row>*{flex:1}.pill{border:1px solid #6487a8;padding:6px 10px;border-radius:20px}.hidden{display:none}.answer-option.selected{outline:2px solid #ffd76b;background:#28537d}@media(max-width:600px){.wrap{padding:15px 12px}.panel{padding:14px}}
</style>'''

def ng_page(title, body):
    token = generate_csrf()
    settings = """<div id="nakano-settings"><button id="gearBtn" aria-label="Configuración" title="Configuración">⚙️</button><div id="gearMenu"><b>Configuración</b><a href="/selector">Cambiar perfil</a><a href="/configuracion">Configuración y reportes</a><button type="button" onclick="document.documentElement.dataset.theme='light';localStorage.setItem('nakanoTheme','light')">☀️ Modo claro</button><button type="button" onclick="document.documentElement.dataset.theme='dark';localStorage.setItem('nakanoTheme','dark')">🌙 Modo oscuro</button></div></div><style>#nakano-settings{position:fixed;right:18px;top:16px;z-index:9999}#gearBtn{width:44px;height:44px;border-radius:50%;font-size:22px;background:#17385d;border:1px solid #8dbce9;box-shadow:0 5px 18px #0005}#gearMenu{display:none;position:absolute;right:0;top:52px;width:205px;padding:13px;background:#0b1e35;border:1px solid #6688ad;border-radius:14px;box-shadow:0 12px 30px #0007}#gearMenu.open{display:grid;gap:8px}#gearMenu a,#gearMenu button{display:block;text-decoration:none;text-align:left;padding:9px;border-radius:8px;color:#fff;background:#17385d;border:1px solid #597999;font-size:14px}html[data-theme=light] body{background:#edf5ff;color:#172b43}html[data-theme=light] .panel,html[data-theme=light] #gearMenu{background:#fff;color:#172b43}html[data-theme=light] input,html[data-theme=light] select,html[data-theme=light] textarea{background:#fff;color:#172b43}</style><script>(()=>{const b=document.getElementById('gearBtn'),m=document.getElementById('gearMenu');b.addEventListener('click',()=>m.classList.toggle('open'));document.addEventListener('click',e=>{if(!e.target.closest('#nakano-settings'))m.classList.remove('open')});const t=localStorage.getItem('nakanoTheme');if(t)document.documentElement.dataset.theme=t})();</script>"""
    body = body + settings
    shell = """<!doctype html><html lang="es"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><meta name="csrf-token" content="__TOKEN__"><title>__TITLE__</title>__BASE__</head><body><main class="wrap">__BODY__</main><script>(()=>{const t=document.querySelector("meta[name='csrf-token']").content;document.querySelectorAll("form[method=post],form:not([method])").forEach(f=>{const i=document.createElement("input");i.type="hidden";i.name="csrf_token";i.value=t;f.appendChild(i)});const oldFetch=window.fetch;window.fetch=(url,opts={})=>{opts.headers=Object.assign({},opts.headers||{}, {"X-CSRFToken":t});return oldFetch(url,opts)};})();</script></body></html>"""
    return render_template_string(shell.replace("__TOKEN__", token).replace("__TITLE__", title).replace("__BASE__", NG_BASE).replace("__BODY__", body))

@app.route('/configuracion', methods=['GET','POST'])
def ng_settings_page():
    if 'user' not in session: return redirect(url_for('login'))
    if request.method=='POST':
        message=request.form.get('message','').strip()
        if not message: return 'Escribe el problema antes de enviarlo.',400
        REPORTES_USUARIOS.append({'usuario':str(session.get('user',{}).get('email','Usuario')),'mensaje':message[:2000],'fecha':time.strftime('%Y-%m-%d %H:%M:%S'),'leido':False})
        return redirect('/configuracion?sent=1')
    sent=request.args.get('sent')=='1'
    admin_link='<a href="/admin">Panel de administración</a> · <a href="/admin/monedas">Revisar monedas</a>' if session.get('user_id')==ADMIN_EMAIL else ''
    body="""<header class='top'><a href='/selector'>← Selector</a><h2>⚙️ Configuración</h2><a href='/perfil'>Mi perfil</a></header><section class='panel'><h3>Apariencia</h3><p class='muted'>Elige el modo que prefieras. Se guarda en este navegador.</p><div class='row'><button type='button' onclick=\"document.documentElement.dataset.theme='light';localStorage.setItem('nakanoTheme','light')\">☀️ Modo claro</button><button type='button' onclick=\"document.documentElement.dataset.theme='dark';localStorage.setItem('nakanoTheme','dark')\">🌙 Modo oscuro</button></div>"""+admin_link+"""</section><section class='panel'><h3>Reportar un problema</h3>"""+('<p>Reporte enviado. Gracias por ayudarnos a mejorar.</p>' if sent else '')+"""<form method='post'><textarea name='message' required maxlength='2000' placeholder='Describe el error que encontraste...'></textarea><button>Enviar reporte</button></form></section><style>html[data-theme=light] body{background:#edf5ff;color:#172b43}html[data-theme=light] .panel{background:#fff;color:#172b43}html[data-theme=light] textarea{background:#fff;color:#172b43}</style>"""
    return ng_page('Configuración',body)

def ng_avatar_svg(p, size=220):
    # SVG chibi original, built from editable vector layers; safe enumerated styles only.
    skins={'skin1':'#f4c7a1','skin2':'#d99a70','skin3':'#f0d2b5'}
    hairs={'hair1':'#30243a','hair2':'#6b3e2b','hair3':'#315f9b','hair4':'#b85b83'}
    outfits={'outfit1':('#f4f0e8','#d66b75'),'outfit2':('#e9f2ff','#567bb4'),'outfit3':('#f4d8e7','#8b5ca8'),'outfit4':('#e8f0e8','#548c75'),'outfit5':('#fff0c9','#d49a45')}
    skin=skins.get(p.get('skin'),'#f4c7a1'); hair=hairs.get(p.get('hair'),'#30243a'); shirt,pants=outfits.get(p.get('outfit'),outfits['outfit1'])
    accessory=p.get('accessory','none'); extra=''
    if accessory=='bow': extra='<path d="M145 44 Q160 24 168 45 Q158 59 145 44 M145 44 Q127 24 121 45 Q131 59 145 44" fill="#f28bad" stroke="#542c48" stroke-width="3"/>'
    elif accessory=='glasses': extra='<g fill="none" stroke="#493b55" stroke-width="3"><circle cx="105" cy="105" r="15"/><circle cx="145" cy="105" r="15"/><path d="M120 105h10"/></g>'
    elif accessory=='star': extra='<path d="m165 65 5 10 11 2-8 8 2 11-10-5-10 5 2-11-8-8 11-2z" fill="#ffd45e" stroke="#6a4c20" stroke-width="2"/>'
    emote={'wave':'👋','cheer':'★','jump':'✦'}.get(p.get('emote'),'')
    return f'''<svg class="chibi-avatar" viewBox="0 0 250 330" role="img" aria-label="Avatar chibi 2D" xmlns="http://www.w3.org/2000/svg"><ellipse cx="125" cy="310" rx="67" ry="10" fill="#101c32" opacity=".13"/><path d="M91 237 85 292q0 12 14 12h17l8-61 M159 237l7 55q1 12-13 12h-17l-7-61" fill="{pants}" stroke="#47364a" stroke-width="5" stroke-linejoin="round"/><path d="M84 295h28q8 0 9 11H78q-4-7 6-11 M140 295h28q10 0 8 11h-40q-3-7 4-11" fill="#f7f4ef" stroke="#47364a" stroke-width="4"/><path d="M82 163q-23 2-27 28l-9 47q-2 12 10 15 10 2 14-9l15-39 M168 163q23 2 27 28l9 47q2 12-10 15-10 2-14-9l-15-39" fill="{skin}" stroke="#47364a" stroke-width="5" stroke-linecap="round"/><path d="M82 158q43-24 86 0l18 79q-61 35-122 0z" fill="{shirt}" stroke="#47364a" stroke-width="5"/><path d="M111 176q14 12 28 0l-5 17h-18z" fill="{pants}"/><path d="M125 36q-58 0-62 66l5 50q3 28 24 40l9-31h49l9 31q24-13 27-42l4-50q-5-64-65-64" fill="{hair}" stroke="#47364a" stroke-width="5"/><ellipse cx="125" cy="112" rx="53" ry="62" fill="{skin}" stroke="#47364a" stroke-width="5"/><path d="M73 103q-5-63 54-65 52 0 54 56-26-17-35-36-24 27-73 30z" fill="{hair}" stroke="#47364a" stroke-width="5"/><path d="M94 115q9-9 18 0 M139 115q9-9 18 0" fill="none" stroke="#47364a" stroke-width="4" stroke-linecap="round"/><ellipse cx="105" cy="130" rx="6" ry="9" fill="#47364a"/><ellipse cx="146" cy="130" rx="6" ry="9" fill="#47364a"/><path d="M118 151q8 8 16 0" fill="none" stroke="#b85b70" stroke-width="3" stroke-linecap="round"/><ellipse cx="86" cy="143" rx="10" ry="5" fill="#ef9ba6" opacity=".55"/><ellipse cx="164" cy="143" rx="10" ry="5" fill="#ef9ba6" opacity=".55"/>{extra}<text x="203" y="78" font-size="25" fill="#f5c85b">{emote}</text></svg>'''

def ng_avatar_for(uid, space='quiz'):
    profile=ng_profile(uid)
    field='academy_avatar' if space=='academy' else 'quiz_avatar'
    try: overlay=json.loads(profile.get(field) or '{}')
    except Exception: overlay={}
    return {**profile,**(overlay if isinstance(overlay,dict) else {})}

@app.route('/perfil')
def ng_profile_page():
    if 'user' not in session: return redirect(url_for('login'))
    p=ng_profile(); user=session.get('user',{}); name=escape(str(user.get('name','Usuario')))
    quiz_p=ng_avatar_for(ng_uid(),'quiz'); academy_p=ng_avatar_for(ng_uid(),'academy')
    owned=set(json.loads(p['inventory']))
    with ng_db() as con:
        items=[dict(x) for x in con.execute('SELECT * FROM ng_items ORDER BY kind,price').fetchall()]
        movements=[dict(x) for x in con.execute('SELECT amount,reason,created FROM ng_coin_transactions WHERE uid=? ORDER BY created DESC LIMIT 12',(ng_uid(),)).fetchall()]
    categories={'outfit':'Vestimentas','accessory':'Accesorios','emote':'Emotes','hair':'Peinados'}
    cards=''.join(f'''<article class="item"><div class="shop-emoji">{escape(i['emoji'])}</div><h3>{escape(i['name'])}</h3><p class="muted">{categories.get(i['kind'],'Artículo')}</p><p class="coin">🪙 {i['price']}</p>{('<span class="owned">En tu inventario</span>' if i['value'] in owned else f'<button type="button" onclick="buyItem(\'{i["id"]}\')">Comprar</button>')}</article>''' for i in items)
    options=lambda kind,current: ''.join(f'<option value="{v}" {"selected" if current==v else ""}>{label}</option>' for v,label in kind)
    outfits=[('outfit1','Ropa casual inicial'),('outfit2','Sudadera azul'),('outfit3','Conjunto rosa'),('outfit4','Conjunto verde'),('outfit5','Conjunto amarillo')]
    hairs=[('hair1','Cabello oscuro'),('hair2','Cabello castaño'),('hair3','Cabello azul'),('hair4','Cabello rosa')]
    accessories=[('none','Sin accesorio'),('glasses','Lentes'),('bow','Lazo'),('star','Broche estrella')]
    emotes=[('wave','Saludo'),('cheer','Victoria'),('jump','Celebración')]
    history=''.join(f'<p>{"+" if m["amount"]>0 else ""}{m["amount"]} 🪙 · {escape(m["reason"])} · {time.strftime("%d/%m/%Y %H:%M",time.localtime(m["created"]))}</p>' for m in movements) or '<p class="muted">Aún no tienes movimientos.</p>'
    html=f'''<header class="top"><a href="/selector">← Selector</a><h2>Mi perfil</h2><span class="pill coin">🪙 {p['coins']} monedas</span></header>
    <section class="panel profile-grid"><div class="profile-avatar-area"><h3>Avatar Quiz Arena</h3><div class="avatar-stage">{ng_avatar_svg(quiz_p)}</div><p class="muted">Este avatar aparece en las salas y clasificaciones de Quiz Arena.</p></div><div class="profile-avatar-area"><h3>Avatar Nakano Academy</h3><div class="avatar-stage">{ng_avatar_svg(academy_p)}</div><p class="muted">Este avatar aparece en tus exámenes de Nakano Academy.</p></div><div class="profile-avatar-area"><h2>{name}</h2><p class="muted">Los dos avatares se personalizan por separado. Los artículos comprados se comparten en tu inventario.</p><a class="shop-link" href="#tienda">🛍️ Tiendita</a></div><div><h3>Tu inventario</h3><p>Peinados, vestimentas, accesorios y emotes comprados se guardan en tu cuenta.</p><p class="muted">Completa exámenes de Academy y partidas de Quiz Arena para conseguir 🪙 monedas.</p></div></section>
    <section class="panel" id="editor"><h2>Personalizar avatares</h2><p class="muted">Puedes usar combinaciones diferentes en cada espacio. Solo podrás equipar artículos que ya tengas.</p><div class="grid"><form method="post" action="/perfil/equipar"><input type="hidden" name="space" value="quiz"><h3>Quiz Arena</h3><label>Peinado</label><select name="hair">{options(hairs,quiz_p['hair'])}</select><label>Vestimenta</label><select name="outfit">{options(outfits,quiz_p['outfit'])}</select><label>Accesorio</label><select name="accessory">{options(accessories,quiz_p['accessory'])}</select><label>Emote</label><select name="emote">{options(emotes,quiz_p['emote'])}</select><button>Guardar avatar Quiz</button></form><form method="post" action="/perfil/equipar"><input type="hidden" name="space" value="academy"><h3>Nakano Academy</h3><label>Peinado</label><select name="hair">{options(hairs,academy_p['hair'])}</select><label>Vestimenta</label><select name="outfit">{options(outfits,academy_p['outfit'])}</select><label>Accesorio</label><select name="accessory">{options(accessories,academy_p['accessory'])}</select><label>Emote</label><select name="emote">{options(emotes,academy_p['emote'])}</select><button>Guardar avatar Academy</button></form></div></section>
    <section class="panel" id="movimientos"><h2>Historial de monedas</h2>{history}</section>
    <section class="panel" id="tienda"><h2>🛍️ Tiendita</h2><p class="muted">Cinco atuendos iniciales y artículos adicionales. Compra con tus monedas 🪙; cada artículo queda guardado en tu inventario.</p><div class="grid">{cards}</div></section><p><a href="/selector">Volver a los espacios</a></p>
    <style>.profile-grid{{display:grid;grid-template-columns:1fr 1fr;gap:24px;align-items:center}}.profile-avatar-area{{text-align:center}}.avatar-stage{{width:min(100%,300px);margin:0 auto 12px;padding:12px;border:1px solid #6f91b2;border-radius:24px;background:radial-gradient(circle at 50% 20%,#315174,#10243d 75%);}}.chibi-avatar{{display:block;width:100%;height:auto;max-height:340px}}.shop-link{{display:inline-block;text-align:center;padding:10px 14px;border:1px solid #8dbce9;border-radius:12px;text-decoration:none;background:#17385d;color:#fff}}.shop-emoji{{font-size:42px;text-align:center}}.owned{{display:block;padding:10px;text-align:center;color:#9ee5bd}}.item{{background:#102944}}.item h3{{text-align:center}}.item .coin{{text-align:center}}.item button{{width:100%}}@media(max-width:680px){{.profile-grid{{grid-template-columns:1fr}}}}</style>
    <script>async function buyItem(id){{const r=await fetch('/api/tienda/comprar',{{method:'POST',headers:{{'Content-Type':'application/json'}},body:JSON.stringify({{id}})}});const d=await r.json();alert(d.message);if(d.ok)location.reload()}}</script>'''
    return ng_page('Mi perfil',html)

@app.route('/perfil/equipar',methods=['POST'])
def ng_equip():
    if 'user' not in session:return redirect(url_for('login'))
    uid=ng_uid(); p=ng_profile(uid)
    allowed={'hair':{'hair1','hair2','hair3','hair4'},'outfit':{'outfit1','outfit2','outfit3','outfit4','outfit5'},'accessory':{'none','glasses','bow','star'},'emote':{'wave','cheer','jump'}}
    inventory=set(json.loads(p['inventory']))
    vals={k:request.form.get(k,p[k]) for k in allowed}
    mapping={'hair':vals['hair'],'outfit':vals['outfit'],'accessory':vals['accessory'],'emote':vals['emote']}
    for k,v in mapping.items():
        if v not in allowed[k] or (v not in inventory and v not in {'hair1','outfit1','none','wave'}):return 'Ese artículo no está en tu inventario.',403
    space=request.form.get('space','base')
    with ng_db() as con:
        if space in ('quiz','academy'):
            field='quiz_avatar' if space=='quiz' else 'academy_avatar'
            try: config=json.loads(p.get(field) or '{}')
            except Exception: config={}
            config.update(mapping)
            con.execute(f'UPDATE ng_profiles SET {field}=? WHERE uid=?',(json.dumps(config),uid))
        else:
            con.execute('UPDATE ng_profiles SET hair=?,outfit=?,accessory=?,emote=? WHERE uid=?',(vals['hair'],vals['outfit'],vals['accessory'],vals['emote'],uid))
    return redirect('/perfil')

@app.route('/api/tienda')
def ng_shop_api():
    if 'user' not in session:return jsonify({'error':'Sesión requerida'}),401
    p=ng_profile(); inv=set(json.loads(p['inventory']))
    with ng_db() as con: rows=con.execute('SELECT * FROM ng_items ORDER BY kind,price').fetchall()
    return jsonify({'coins':p['coins'],'inventory':list(inv),'items':[dict(x) for x in rows]})

@app.route('/api/tienda/comprar',methods=['POST'])
def ng_buy():
    if 'user' not in session:return jsonify({'ok':False,'message':'Inicia sesión.'}),401
    item_id=(request.json or {}).get('id',''); uid=ng_uid()
    with ng_db() as con:
        con.execute('BEGIN IMMEDIATE')
        con.execute('INSERT OR IGNORE INTO ng_profiles(uid) VALUES(?)',(uid,))
        item=con.execute('SELECT * FROM ng_items WHERE id=?',(item_id,)).fetchone(); p=con.execute('SELECT * FROM ng_profiles WHERE uid=?',(uid,)).fetchone()
        if not item:return jsonify({'ok':False,'message':'Artículo no encontrado.'}),404
        inv=set(json.loads(p['inventory']))
        if item['value'] in inv:return jsonify({'ok':False,'message':'Ya tienes este artículo.'})
        if p['coins']<item['price']:return jsonify({'ok':False,'message':'No tienes monedas suficientes.'})
        inv.add(item['value']);con.execute('UPDATE ng_profiles SET coins=coins-?,inventory=? WHERE uid=?',(item['price'],json.dumps(sorted(inv)),uid))
        con.execute('INSERT INTO ng_coin_transactions(uid,amount,reason,reference,created) VALUES(?,?,?,?,?)',(uid,-int(item['price']),'tienda_compra',f"{item_id}:{uuid4().hex}",time.time()))
    return jsonify({'ok':True,'message':'¡Artículo comprado! Ya está en tu inventario.'})

@app.route('/admin/monedas')
def ng_admin_coins():
    if 'user' not in session:return redirect(url_for('login'))
    if session.get('user_id')!=ADMIN_EMAIL:return 'No autorizado',403
    with ng_db() as con:
        rows=con.execute('SELECT t.uid,t.amount,t.reason,t.reference,t.created,p.coins FROM ng_coin_transactions t LEFT JOIN ng_profiles p ON p.uid=t.uid ORDER BY t.created DESC LIMIT 150').fetchall()
        totals=con.execute('SELECT COUNT(*) n,COALESCE(SUM(amount),0) amount FROM ng_coin_transactions').fetchone()
    body=f'''<header class="top"><a href="/admin">← Administración</a><h2>Auditoría de monedas</h2><span class="pill">{totals['n']} movimientos</span></header><section class="panel"><h3>Resumen</h3><p>Balance neto de movimientos registrados: {totals['amount']}</p><p class="muted">Vista de revisión; no permite editar saldos manualmente.</p></section><section class="panel"><div style="overflow:auto"><table style="width:100%;border-collapse:collapse"><thead><tr><th>Usuario</th><th>Movimiento</th><th>Motivo</th><th>Referencia</th><th>Saldo actual</th><th>Fecha</th></tr></thead><tbody>{''.join(f"<tr><td>{escape(r['uid'][:24])}</td><td>{r['amount']:+d} 🪙</td><td>{escape(r['reason'])}</td><td>{escape(r['reference'][:24])}</td><td>{r['coins'] or 0}</td><td>{time.strftime('%d/%m/%Y %H:%M',time.localtime(r['created']))}</td></tr>" for r in rows)}</tbody></table></div></section>'''
    return ng_page('Auditoría de monedas',body)

# Generación común de preguntas: búsqueda breve + Groq. Solo se llama al crear una prueba/sala.
def ng_generate_questions(subject, topic, count=10):
    if cliente is None:
        raise RuntimeError('La generación con IA no está disponible: configura GROQ_API_KEY en Render.')
    research=[]
    query=f"{subject} {topic} explicación conceptos datos educativos"
    try:
        for item in DDGS().text(query, max_results=5):
            title=(item.get('title') or '').strip(); body=(item.get('body') or '').strip()
            if title or body: research.append((title+': '+body)[:700])
    except Exception:
        pass
    prompt=f'''Crea exactamente {count} preguntas educativas de opción múltiple sobre la materia {subject!r} y el tema específico {topic!r}.
Usa información correcta y evita ambigüedades. Cada pregunta tendrá cinco opciones distintas A, B, C, D y E, una sola respuesta correcta.
Devuelve SOLO JSON válido con esta estructura: {{"questions":[{{"q":"pregunta","opts":["A","B","C","D","E"],"correct":0,"explanation":"explicación breve"}}]}}.
El campo correct es un índice entero entre 0 y 4. No incluyas markdown ni texto fuera del JSON.
Información de consulta (puede estar vacía):\n{chr(10).join(research)[:4500]}'''
    response=cliente.chat.completions.create(model='openai/gpt-oss-120b',messages=[{'role':'system','content':'Eres un generador riguroso de evaluaciones académicas. Cumple exactamente el formato JSON.'},{'role':'user','content':prompt}],temperature=0.25,max_tokens=4500,reasoning_effort='low')
    raw=(response.choices[0].message.content or '').strip()
    raw=re.sub(r'^```(?:json)?\s*|\s*```$','',raw,flags=re.I)
    try: data=json.loads(raw)
    except Exception as exc: raise ValueError('La IA devolvió un formato que no pude leer. Inténtalo otra vez.') from exc
    questions=data.get('questions',[]) if isinstance(data,dict) else []
    valid=[]
    for q in questions:
        opts=q.get('opts',q.get('options',[])) if isinstance(q,dict) else []
        correct=q.get('correct',0) if isinstance(q,dict) else -1
        if isinstance(correct,str) and correct.upper() in 'ABCDE': correct='ABCDE'.index(correct.upper())
        if isinstance(q,dict) and isinstance(q.get('q'),str) and len(opts)==5 and all(isinstance(x,str) and x.strip() for x in opts) and len({x.strip().casefold() for x in opts})==5 and isinstance(correct,int) and 0<=correct<5:
            valid.append({'q':q['q'].strip()[:500],'opts':[x.strip()[:250] for x in opts],'correct':correct,'explanation':str(q.get('explanation',''))[:600]})
        if len(valid)==count: break
    if len(valid)!=count: raise ValueError(f'La IA generó {len(valid)} preguntas válidas de {count}. Vuelve a intentarlo.')
    return valid

def ng_error_page(title, message, back='/selector'):
    return ng_page(title, f'<section class="panel"><h2>No se pudo completar</h2><p>{escape(str(message))}</p><a href="{back}">Volver</a></section>'), 400

def ng_exam_card(exam):
    return f'''<article class="item"><h3>{escape(exam['subject'])}</h3><p>{escape(exam['topic'])}</p><p class="muted">{len(json.loads(exam['questions']))} preguntas · {exam['seconds']} s por pregunta</p><a href="/academy/examen/{exam['id']}">Abrir examen</a></article>'''

@app.route('/nakano-academy')
def ng_academy():
    if 'user' not in session: return redirect(url_for('login'))
    uid=ng_uid()
    with ng_db() as con:
        exams=con.execute('SELECT * FROM ng_exams WHERE uid=? AND active=1 AND (expires=0 OR expires>=?) ORDER BY created DESC',(uid,time.time())).fetchall()
        attempts={r['exam_id']:dict(r) for r in con.execute('SELECT * FROM ng_exam_attempts WHERE uid=?',(uid,)).fetchall()}
    cards=[]
    for exam in exams:
        card=ng_exam_card(exam)
        attempt=attempts.get(exam['id'])
        if attempt: card=card.replace('Abrir examen',f"Completado · {attempt['score']}/{attempt['total']}")
        cards.append(card)
    html=f'''<header class="top"><a href="/selector">← Selector</a><h2>NAKANO ACADEMY</h2><span class="pill coin">🪙 {ng_profile()['coins']}</span><a href="/perfil">Mi avatar</a></header><div class="academy-avatar">{ng_avatar_svg(ng_avatar_for(uid,'academy'))}</div>
    <section class="panel"><h2>Crear un examen</h2><p class="muted">Solo evaluaciones. La IA investiga el tema y prepara preguntas con cinco alternativas.</p>
    <form method="post" action="/academy/crear"><label>Materia / curso</label><input name="subject" maxlength="70" required placeholder="Ej. Biología, Matemáticas, Agronomía"><label>Tema específico</label><input name="topic" maxlength="120" required placeholder="Ej. Fotosíntesis, ecuaciones, suelos"><div class="row"><div><label>Plazo del examen (días)</label><select name="days"><option>1</option><option selected>7</option><option>15</option><option>30</option></select></div><div><label>Tiempo por pregunta</label><select name="seconds"><option>15</option><option selected>30</option><option>45</option><option>60</option><option>90</option></select></div></div><button>Generar examen con IA</button></form></section>
    <section class="panel"><h2>Mis exámenes</h2><div class="grid">{''.join(cards) if cards else '<p class="muted">Todavía no has creado exámenes.</p>'}</div></section><p class="muted">Cada examen completado entrega 6 monedas. Cada intento se registra una sola vez.</p>'''
    return ng_page('Nakano Academy',html)

@app.route('/academy/crear',methods=['POST'])
def ng_course_create():
    if 'user' not in session:return redirect(url_for('login'))
    subject=request.form.get('subject','').strip()[:70]; topic=request.form.get('topic','').strip()[:120]
    try: days=max(1,min(30,int(request.form.get('days',7)))); seconds=max(15,min(90,int(request.form.get('seconds',30))))
    except (TypeError,ValueError): return ng_error_page('Nakano Academy','Revisa los valores del examen.','/nakano-academy')
    if not subject or not topic:return ng_error_page('Nakano Academy','Debes indicar la materia y el tema.','/nakano-academy')
    try: questions=ng_generate_questions(subject,topic,10)
    except Exception as exc:return ng_error_page('Nakano Academy',str(exc),'/nakano-academy')
    exam_id=uuid4().hex[:12]
    with ng_db() as con:con.execute('INSERT INTO ng_exams(id,uid,subject,topic,days,seconds,questions,created,expires) VALUES(?,?,?,?,?,?,?,?,?)',(exam_id,ng_uid(),subject,topic,days,seconds,json.dumps(questions,ensure_ascii=False),time.time(),time.time()+days*86400))
    return redirect('/academy/examen/'+exam_id)

@app.route('/academy/examen/<exam_id>')
def ng_exam(exam_id):
    if 'user' not in session:return redirect(url_for('login'))
    with ng_db() as con:
        exam=con.execute('SELECT * FROM ng_exams WHERE id=? AND uid=? AND (expires=0 OR expires>=?)',(exam_id,ng_uid(),time.time())).fetchone()
        attempt=con.execute('SELECT * FROM ng_exam_attempts WHERE exam_id=? AND uid=?',(exam_id,ng_uid())).fetchone()
    if not exam:return 'Examen no encontrado',404
    if attempt:return ng_page('Resultado del examen',f'''<header class="top"><a href="/nakano-academy">← Academy</a><span class="pill coin">🪙 +6 monedas</span></header><section class="panel"><h2>{escape(exam['subject'])}: {escape(exam['topic'])}</h2><h3>Resultado: {attempt['score']} / {attempt['total']}</h3><p>Este examen ya fue completado. La recompensa no se puede cobrar otra vez.</p><a href="/nakano-academy">Volver a mis exámenes</a></section>''')
    questions=json.loads(exam['questions'])
    safe_questions=[{'q':q['q'],'opts':q['opts']} for q in questions]
    payload=json.dumps(safe_questions,ensure_ascii=False).replace('</','<\\/')
    html=f'''<header class="top"><a href="/nakano-academy">← Academy</a><h2>EXAMEN</h2><span class="pill coin">🪙 {ng_profile()['coins']}</span></header><section class="panel"><h2>{escape(exam['subject'])}</h2><p>{escape(exam['topic'])}</p><p class="muted">10 preguntas · A, B, C, D y E · {exam['seconds']} segundos por pregunta</p><div id="examProgress">Pregunta 1 de 10</div><div id="examTimer" class="pill">{exam['seconds']} s</div><div id="examQuestion"></div><div class="row"><button id="nextExam" type="button">Siguiente</button></div><div id="examResult"></div></section>
    <script>const qs={payload},seconds={exam['seconds']},examId='{exam_id}';let idx=0,answers=Array(qs.length).fill(null),remaining=seconds,timer=null,locked=false;const qel=document.getElementById('examQuestion'),tel=document.getElementById('examTimer'),next=document.getElementById('nextExam');function render(){{locked=false;remaining=seconds;tel.textContent=remaining+' s';document.getElementById('examProgress').textContent='Pregunta '+(idx+1)+' de '+qs.length;let q=qs[idx];qel.innerHTML='<h3>'+esc(q.q)+'</h3>'+q.opts.map((o,i)=>'<button type="button" class="answer-option" data-i="'+i+'">'+String.fromCharCode(65+i)+'. '+esc(o)+'</button>').join('');qel.querySelectorAll('button').forEach(b=>b.onclick=()=>{{if(locked)return;locked=true;answers[idx]=Number(b.dataset.i);qel.querySelectorAll('button').forEach(x=>x.disabled=true);b.classList.add('selected')}});next.textContent=idx===qs.length-1?'Entregar examen':'Siguiente';clearInterval(timer);timer=setInterval(()=>{{remaining--;tel.textContent=Math.max(0,remaining)+' s';if(remaining<=0)advance()}},1000)}}function esc(s){{return String(s).replace(/[&<>"']/g,c=>({{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}}[c]))}}function advance(){{if(idx<qs.length-1){{idx++;render()}}else submitExam()}}next.onclick=advance;async function submitExam(){{clearInterval(timer);next.disabled=true;const r=await fetch('/academy/examen/'+examId+'/entregar',{{method:'POST',headers:{{'Content-Type':'application/json'}},body:JSON.stringify({{answers}})}});const d=await r.json();document.getElementById('examResult').innerHTML=d.ok?'<h2>Resultado: '+d.score+' / '+d.total+'</h2><p>🪙 Recompensa: '+d.coins+' monedas</p><a href="/nakano-academy">Volver a Academy</a>':'<p>'+esc(d.error||'No se pudo entregar el examen')+'</p>';qel.innerHTML='';next.hidden=true}}function esc(s){{return String(s).replace(/[&<>"']/g,c=>({{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}}[c]))}}render();</script><style>.answer-option{{display:block;width:100%;text-align:left;margin:8px 0}}.answer-option.selected{{outline:2px solid #ffd76b;background:#28537d}}#examTimer{{display:inline-block;margin:10px 0}}</style>'''
    return ng_page('Examen Academy',html)

@app.route('/academy/examen/<exam_id>/entregar',methods=['POST'])
def ng_exam_submit(exam_id):
    if 'user' not in session:return jsonify({'ok':False,'error':'Sesión requerida'}),401
    data=request.get_json(silent=True) or {}; answers=data.get('answers',[]); uid=ng_uid(); attempt_id=uuid4().hex
    with ng_db() as con:
        con.execute('BEGIN IMMEDIATE')
        exam=con.execute('SELECT * FROM ng_exams WHERE id=? AND uid=? AND active=1 AND (expires=0 OR expires>=?)',(exam_id,uid,time.time())).fetchone()
        if not exam:return jsonify({'ok':False,'error':'Examen no encontrado'}),404
        old=con.execute('SELECT * FROM ng_exam_attempts WHERE exam_id=? AND uid=?',(exam_id,uid)).fetchone()
        if old:return jsonify({'ok':True,'duplicate':True,'error':'Este examen ya fue completado.','score':old['score'],'total':old['total'],'coins':0})
        qs=json.loads(exam['questions']); score=0
        if not isinstance(answers,list):answers=[]
        clean=[]
        for i,q in enumerate(qs):
            a=answers[i] if i<len(answers) else None
            try:a=int(a)
            except (TypeError,ValueError):a=-1
            correct=a==q['correct'];score+=int(correct);clean.append({'answer':a,'correct':correct})
        con.execute('INSERT INTO ng_exam_attempts(id,exam_id,uid,answers,score,total,completed,rewarded) VALUES(?,?,?,?,?,?,?,1)',(attempt_id,exam_id,uid,json.dumps(clean),score,len(qs),time.time()))
        con.execute('INSERT OR IGNORE INTO ng_profiles(uid) VALUES(?)',(uid,))
        cur=con.execute('INSERT OR IGNORE INTO ng_coin_transactions(uid,amount,reason,reference,created) VALUES(?,?,?,?,?)',(uid,6,'academy_exam',attempt_id,time.time()))
        if cur.rowcount:con.execute('UPDATE ng_profiles SET coins=coins+6 WHERE uid=?',(uid,))
    return jsonify({'ok':True,'score':score,'total':len(qs),'coins':6 if cur.rowcount else 0})

# QUIZ ARENA: salas compartidas, opciones A-E, ranking y recompensas idempotentes.
def ng_room_questions(room):
    return json.loads(room['tie_questions'] if room['state']=='tie' else room['questions'])

def ng_rank_players(players, tie=False):
    if tie:return sorted(players,key=lambda p:(-p['tie_score'],p['tie_ms'],p['joined']))
    return sorted(players,key=lambda p:(-p['score'],p['total_ms'],p['joined']))

def ng_award_quiz_results(con, code, players):
    ranked=sorted(players,key=lambda p:(-p['score'],-p.get('tie_score',0),p.get('tie_ms',0),p['total_ms'],p['joined']))
    # Posición compartida si los criterios de puntuación y tiempo siguen idénticos.
    rank=0; previous=None
    for index,p in enumerate(ranked,1):
        key=(p['score'],p.get('tie_score',0),p.get('tie_ms',0))
        if key!=previous:rank=index;previous=key
        if rank==1:reward=80
        elif rank==2:reward=50
        elif rank==3:reward=20
        elif 4<=rank<=9:reward=3+min(6,((p['score']+p.get('tie_score',0))*6)//10)
        else:reward=0
        if reward:
            con.execute('INSERT OR IGNORE INTO ng_coin_transactions(uid,amount,reason,reference,created) VALUES(?,?,?,?,?)',(p['uid'],reward,'quiz_arena',f'{code}:{rank}',time.time()))
            # La clave única por usuario/partida evita pagos dobles; el uid forma parte de la clave.
            cur=con.execute('SELECT changes() n').fetchone()['n']
            if cur:con.execute('UPDATE ng_profiles SET coins=coins+? WHERE uid=?',(reward,p['uid']))

def ng_advance_room(con, room):
    now=time.time(); tie=room['state']=='tie'; qs=ng_room_questions(room); idx=room['current']
    if room['state'] not in ('playing','tie') or idx>=len(qs):return
    active=json.loads(room['tie_players']) if tie else [r['uid'] for r in con.execute('SELECT uid FROM ng_players WHERE code=?',(room['code'],)).fetchall()]
    if now < room['question_started'] + room['seconds']:return
    for uid in active:
        p=con.execute('SELECT * FROM ng_players WHERE code=? AND uid=?',(room['code'],uid)).fetchone()
        if not p:continue
        arr=json.loads(p['tie_answers'] if tie else p['answers'])
        if len(arr)<=idx:
            arr.append({'i':idx,'answer':-1,'correct':False,'ms':room['seconds']*1000})
            if tie:con.execute('UPDATE ng_players SET tie_answers=?,tie_ms=tie_ms+? WHERE code=? AND uid=?',(json.dumps(arr),room['seconds']*1000,room['code'],uid))
            else:con.execute('UPDATE ng_players SET answers=?,total_ms=total_ms+? WHERE code=? AND uid=?',(json.dumps(arr),room['seconds']*1000,room['code'],uid))
    next_idx=idx+1
    if next_idx<len(qs):
        con.execute('UPDATE ng_rooms SET current=?,question_started=? WHERE code=?',(next_idx,now,room['code']));return
    if not tie:
        players=[dict(x) for x in con.execute('SELECT * FROM ng_players WHERE code=?',(room['code'],)).fetchall()]
        ordered=sorted(players,key=lambda p:-p['score']); tied=[]
        for i,p in enumerate(ordered):
            same=[x for x in ordered if x['score']==p['score']]
            first=ordered.index(same[0]); last=first+len(same)-1
            if len(same)>1 and first<3 and last>=0:tied.extend(x['uid'] for x in same)
        tied=list(dict.fromkeys(tied))
        if len(tied)>1:
            con.execute('UPDATE ng_rooms SET state="tie",current=0,tie_players=?,question_started=?,tie_round=tie_round+1 WHERE code=?',(json.dumps(tied),now,room['code']));return
    players=[dict(x) for x in con.execute('SELECT * FROM ng_players WHERE code=?',(room['code'],)).fetchall()]
    con.execute('UPDATE ng_rooms SET state="finished",rewarded=1 WHERE code=?',(room['code'],))
    con.execute('INSERT OR IGNORE INTO ng_profiles(uid) SELECT uid FROM ng_players WHERE code=?',(room['code'],))
    ng_award_quiz_results(con,room['code'],players)

@app.route('/quiz-arena')
def ng_quiz_home():
    if 'user' not in session:return redirect(url_for('login'))
    uid=ng_uid()
    with ng_db() as con:
        rooms=con.execute("SELECT r.code,r.title,r.subject,r.topic,r.state,r.created,(SELECT COUNT(*) FROM ng_players p WHERE p.code=r.code) AS players FROM ng_rooms r JOIN ng_players mine ON mine.code=r.code WHERE mine.uid=? ORDER BY r.created DESC LIMIT 12",(uid,)).fetchall()
    recent=''.join(f'''<article class="item"><h3>{escape(r['title'])}</h3><p>{escape(r['subject'])} · {escape(r['topic'])}</p><p class="muted">Sala {r['code']} · {r['players']} jugadores · {r['state']}</p><a href="/quiz/sala/{r['code']}">Entrar</a></article>''' for r in rooms)
    html=f'''<header class="top"><a href="/selector">← Selector</a><h2>QUIZ ARENA</h2><a class="pill coin" href="/perfil">🪙 {ng_profile()['coins']}</a></header><section class="panel"><h2>Crear una sala</h2><p class="muted">La IA investiga el tema y crea 10 preguntas con opciones A, B, C, D y E. Se necesitan al menos 2 jugadores para iniciar. Si hay empate en el podio, se habilitan 3 preguntas adicionales.</p><form method="post" action="/quiz/crear"><label>Nombre de la sala / quiz</label><input name="title" maxlength="50" required placeholder="Ej. Desafío de biología"><label>Materia</label><input name="subject" maxlength="70" required placeholder="Ej. Biología"><label>Tema específico</label><input name="topic" maxlength="120" required placeholder="Ej. Genética mendeliana"><div class="row"><div><label>Cantidad de jugadores</label><select name="limit">{''.join(f'<option value="{n}" {"selected" if n==8 else ""}>{n}</option>' for n in range(2,13))}</select></div><div><label>Tiempo por pregunta</label><select name="seconds"><option>10</option><option selected>20</option><option>30</option><option>45</option><option>60</option></select></div></div><button>Crear quiz con IA</button></form></section><section class="panel"><h2>Unirse a una sala</h2><form method="post" action="/quiz/unirse"><input name="code" maxlength="6" placeholder="Código de sala" required><button>Unirme</button></form></section><section class="panel"><h2>Mis salas recientes</h2><div class="grid">{recent or '<p class="muted">Todavía no has participado en salas.</p>'}</div></section><section class="panel"><h3>Recompensas</h3><p>1.º: 80 monedas · 2.º: 50 · 3.º: 20. Puestos 4.º–9.º: de 3 a 9 monedas según respuestas correctas.</p></section>'''
    return ng_page('Quiz Arena',html)

@app.route('/quiz/crear',methods=['POST'])
def ng_quiz_create():
    if 'user' not in session:return redirect(url_for('login'))
    title=request.form.get('title','Quiz').strip()[:50];subject=request.form.get('subject','').strip()[:70];topic=request.form.get('topic','').strip()[:120]
    try:limit=max(2,min(12,int(request.form.get('limit',8))));seconds=max(10,min(60,int(request.form.get('seconds',20))))
    except (TypeError,ValueError):return ng_error_page('Quiz Arena','Revisa la cantidad de jugadores y el tiempo.','/quiz-arena')
    if not title or not subject or not topic:return ng_error_page('Quiz Arena','Completa el nombre, materia y tema.','/quiz-arena')
    try:generated=ng_generate_questions(subject,topic,13)
    except Exception as exc:return ng_error_page('Quiz Arena',str(exc),'/quiz-arena')
    qs,tie_qs=generated[:10],generated[10:13];uid=ng_uid();code=''.join(random.choices('ABCDEFGHJKLMNPQRSTUVWXYZ23456789',k=6))
    with ng_db() as con:
        con.execute('INSERT INTO ng_rooms(code,host,title,questions,created,subject,topic,max_players,seconds,tie_questions) VALUES(?,?,?,?,?,?,?,?,?,?)',(code,uid,title,json.dumps(qs,ensure_ascii=False),time.time(),subject,topic,limit,seconds,json.dumps(tie_qs,ensure_ascii=False)))
        con.execute('INSERT INTO ng_players(code,uid,name,joined) VALUES(?,?,?,?)',(code,uid,str(session.get('user',{}).get('name','Anfitrión'))[:40],time.time()))
    return redirect('/quiz/sala/'+code)

@app.route('/quiz/unirse',methods=['POST'])
def ng_quiz_join():
    if 'user' not in session:return redirect(url_for('login'))
    code=request.form.get('code','').upper().strip();uid=ng_uid()
    with ng_db() as con:
        con.execute('BEGIN IMMEDIATE');room=con.execute('SELECT * FROM ng_rooms WHERE code=?',(code,)).fetchone()
        if not room or room['state']!='waiting':return ng_error_page('Quiz Arena','La sala no existe o ya comenzó.','/quiz-arena')
        count=con.execute('SELECT COUNT(*) n FROM ng_players WHERE code=?',(code,)).fetchone()['n']
        if count>=room['max_players']:return ng_error_page('Quiz Arena','La sala está llena.','/quiz-arena')
        con.execute('INSERT OR IGNORE INTO ng_players(code,uid,name,joined) VALUES(?,?,?,?)',(code,uid,str(session.get('user',{}).get('name','Jugador'))[:40],time.time()))
    return redirect('/quiz/sala/'+code)

@app.route('/quiz/sala/<code>')
def ng_quiz_room(code):
    if 'user' not in session:return redirect(url_for('login'))
    uid=ng_uid()
    with ng_db() as con:
        room=con.execute('SELECT * FROM ng_rooms WHERE code=?',(code,)).fetchone()
        if not room:return 'Sala no encontrada',404
        if not con.execute('SELECT 1 FROM ng_players WHERE code=? AND uid=?',(code,uid)).fetchone():return 'No perteneces a esta sala.',403
        players=con.execute('SELECT name,score,total_ms FROM ng_players WHERE code=? ORDER BY score DESC,total_ms ASC',(code,)).fetchall()
    host=room['host']==uid
    html=f'''<header class="top"><a href="/quiz-arena">← Quiz Arena</a><h2>Sala {code}</h2><span class="pill">{len(players)}/{room['max_players']} jugadores</span></header><section class="panel"><h2>{escape(room['title'])}</h2><p>{escape(room['subject'])} · {escape(room['topic'])}</p><p>Comparte este código: <b>{code}</b></p><div id="players">{''.join('<p>'+escape(p['name'])+' · '+str(p['score'])+' puntos</p>' for p in players)}</div>{'<form method="post" action="/quiz/iniciar/'+code+'"><button>Iniciar partida</button></form>' if host and room['state']=='waiting' else ''}<div id="game"></div><div id="ranking"></div></section>
    <script>const code='{code}';let chosen=false,lastIndex=-1,lastRound='',avatarMap={{}};function esc(s){{return String(s).replace(/[&<>"']/g,c=>({{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}}[c]))}}async function poll(loadAvatars=false){{let r=await fetch('/api/quiz/'+code+(loadAvatars?'?avatars=1':''));if(!r.ok)return;let d=await r.json();if(d.index!==lastIndex||d.round!==lastRound){{chosen=false;lastIndex=d.index;lastRound=d.round}}d.players.forEach(p=>{{if(p.avatar)avatarMap[p.name]=p.avatar}});document.getElementById('players').innerHTML=d.players.map(p=>'<div class="player-row">'+(p.avatar||avatarMap[p.name]||'')+'<span>'+esc(p.name)+' · '+p.score+' puntos</span></div>').join('');if(d.state==='playing'||d.state==='tie'){{if(d.question){{if(!d.answered&&!chosen){{document.getElementById('game').innerHTML='<p>Pregunta '+(d.index+1)+' · '+d.remaining+' s</p><h3>'+esc(d.question.q)+'</h3>'+d.question.opts.map((o,i)=>'<button class="choice" onclick="answer('+i+')">'+String.fromCharCode(65+i)+'. '+esc(o)+'</button>').join('')}}else if(d.answered)document.getElementById('game').innerHTML='<p>Respuesta registrada. Esperando a los demás jugadores…</p>'}}else document.getElementById('game').innerHTML='<p>Esperando al siguiente turno…</p>'}}if(d.state==='finished'){{document.getElementById('game').innerHTML='';document.getElementById('ranking').innerHTML='<h3>Clasificación final</h3>'+d.players.map((p,i)=>'<p>'+(p.place||i+1)+'. '+esc(p.name)+' — '+p.score+' puntos</p>').join('')+'<p>Las monedas se han acreditado una sola vez.</p>'}}}}async function answer(i){{chosen=true;document.querySelectorAll('.choice').forEach(b=>b.disabled=true);await fetch('/api/quiz/'+code+'/answer',{{method:'POST',headers:{{'Content-Type':'application/json'}},body:JSON.stringify({{answer:i}})}});poll()}}poll(true);setInterval(()=>poll(false),1000);</script><style>.player-row{{display:flex;align-items:center;gap:10px;margin:5px 0}}.player-row .chibi-avatar{{width:38px;height:50px}}.academy-avatar{{width:90px;height:100px;overflow:hidden}}.academy-avatar .chibi-avatar{{width:90px;height:120px}}.choice{{display:block;width:100%;text-align:left;margin:8px 0}}</style>'''
    return ng_page('Sala Quiz Arena',html)

@app.route('/quiz/iniciar/<code>',methods=['POST'])
def ng_quiz_start(code):
    if 'user' not in session:return redirect(url_for('login'))
    with ng_db() as con:
        room=con.execute('SELECT * FROM ng_rooms WHERE code=?',(code,)).fetchone()
        if not room or room['host']!=ng_uid():return 'No autorizado',403
        if room['state']!='waiting':return 'La partida ya fue iniciada.',409
        players_count=con.execute('SELECT COUNT(*) n FROM ng_players WHERE code=?',(code,)).fetchone()['n']
        if players_count<2:return ng_error_page('Quiz Arena','Necesitas al menos 2 jugadores para iniciar la partida.','/quiz/sala/'+code)
        con.execute("UPDATE ng_rooms SET state='playing',current=0,question_started=? WHERE code=?",(time.time(),code))
    return redirect('/quiz/sala/'+code)

@app.route('/api/quiz/<code>')
def ng_quiz_state(code):
    if 'user' not in session:return jsonify({'error':'Sesión requerida'}),401
    uid=ng_uid()
    with ng_db() as con:
        room=con.execute('SELECT * FROM ng_rooms WHERE code=?',(code,)).fetchone()
        if not room:return jsonify({'error':'Sala no encontrada'}),404
        member=con.execute('SELECT * FROM ng_players WHERE code=? AND uid=?',(code,uid)).fetchone()
        if not member:return jsonify({'error':'No perteneces a la sala'}),403
        if room['state'] in ('playing','tie') and time.time()>=room['question_started']+room['seconds']:
            con.execute('BEGIN IMMEDIATE')
            ng_advance_room(con,room);room=con.execute('SELECT * FROM ng_rooms WHERE code=?',(code,)).fetchone()
            member=con.execute('SELECT * FROM ng_players WHERE code=? AND uid=?',(code,uid)).fetchone()
        if request.args.get('avatars')=='1':
            players=[dict(p) for p in con.execute('SELECT p.uid,p.name,p.score,p.total_ms,p.tie_score,p.tie_ms,p.joined FROM ng_players p WHERE p.code=?',(code,)).fetchall()]
            for player in players: player['avatar']=ng_avatar_svg(ng_avatar_for(player['uid'],'quiz'))
        else:
            players=[dict(p) for p in con.execute('SELECT name,score,total_ms,tie_score,tie_ms,joined FROM ng_players WHERE code=?',(code,)).fetchall()]
        players=sorted(players,key=lambda p:(-p['score'],-p['tie_score'],p['tie_ms'],p['total_ms'],p['joined']))
        for player in players: player.pop('uid',None)
        if room['state']=='finished':
            previous=None;place=0
            for pos,p in enumerate(players,1):
                key=(p['score'],p['tie_score'],p['tie_ms'])
                if key!=previous:place=pos;previous=key
                p['place']=place
        q=None;answered=False;remaining=0;eligible=True
        if room['state'] in ('playing','tie'):
            eligible=(room['state']!='tie' or uid in json.loads(room['tie_players']))
            qs=ng_room_questions(room);idx=room['current']
            if eligible and idx<len(qs):
                q=qs[idx];arr=json.loads(member['tie_answers'] if room['state']=='tie' else member['answers']);answered=len(arr)>idx
                remaining=max(0,int(room['question_started']+room['seconds']-time.time()+0.999))
    return jsonify({'state':room['state'],'round':room['state'],'index':room['current'],'question':({'q':q['q'],'opts':q['opts']} if q else None),'answered':answered,'eligible':eligible,'remaining':remaining,'players':players})

@app.route('/api/quiz/<code>/answer',methods=['POST'])
def ng_quiz_answer(code):
    if 'user' not in session:return jsonify({'error':'Sesión requerida'}),401
    data=request.get_json(silent=True) or {};ans=data.get('answer');uid=ng_uid()
    try:ans=int(ans)
    except (TypeError,ValueError):return jsonify({'error':'Respuesta inválida'}),400
    if not 0<=ans<=4:return jsonify({'error':'Elige una opción A-E'}),400
    with ng_db() as con:
        con.execute('BEGIN IMMEDIATE');room=con.execute('SELECT * FROM ng_rooms WHERE code=?',(code,)).fetchone()
        if not room or room['state'] not in ('playing','tie'):return jsonify({'error':'Partida no activa'}),400
        p=con.execute('SELECT * FROM ng_players WHERE code=? AND uid=?',(code,uid)).fetchone()
        if not p:return jsonify({'error':'No perteneces a la sala'}),403
        tie=room['state']=='tie';active=json.loads(room['tie_players']) if tie else []
        if tie and uid not in active:return jsonify({'error':'Estás observando el desempate.'}),403
        if time.time()>room['question_started']+room['seconds']:
            ng_advance_room(con,room);return jsonify({'ok':False,'error':'Se terminó el tiempo.'}),409
        idx=room['current'];qs=ng_room_questions(room);q=qs[idx];arr=json.loads(p['tie_answers'] if tie else p['answers'])
        if len(arr)>idx:return jsonify({'ok':True,'duplicate':True})
        elapsed=max(1,min(room['seconds']*1000,int((time.time()-room['question_started'])*1000)))
        correct=ans==q['correct'];arr.append({'i':idx,'answer':ans,'correct':correct,'ms':elapsed})
        if tie:con.execute('UPDATE ng_players SET tie_answers=?,tie_score=tie_score+?,tie_ms=tie_ms+? WHERE code=? AND uid=?',(json.dumps(arr),int(correct),elapsed,code,uid))
        else:con.execute('UPDATE ng_players SET answers=?,score=score+?,total_ms=total_ms+? WHERE code=? AND uid=?',(json.dumps(arr),int(correct),elapsed,code,uid))
        active=active if tie else [r['uid'] for r in con.execute('SELECT uid FROM ng_players WHERE code=?',(code,)).fetchall()]
        done=0
        for player_uid in active:
            row=con.execute('SELECT answers,tie_answers FROM ng_players WHERE code=? AND uid=?',(code,player_uid)).fetchone()
            a=json.loads(row['tie_answers'] if tie else row['answers']);done+=int(len(a)>idx)
        if done>=len(active):
            # Force the transition without waiting for the timer.
            con.execute('UPDATE ng_rooms SET question_started=? WHERE code=?',(time.time()-room['seconds'],code))
            room=con.execute('SELECT * FROM ng_rooms WHERE code=?',(code,)).fetchone();ng_advance_room(con,room)
    return jsonify({'ok':True,'correct':correct})

# El arranque siempre muestra selector; la IA se abre desde la tarjeta correspondiente.

@app.route('/')
def home_selector():
    if 'user' not in session: return redirect(url_for('login'))
    return redirect(url_for('selector'))

if __name__ == '__main__':
    app.run(host='0.0.0.0', port=5000)
