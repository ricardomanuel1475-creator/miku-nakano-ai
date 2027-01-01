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
app.secret_key = os.environ.get('SECRET_KEY', 'MikuNakanoEsLaMejorAsistente2026')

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
app.config['GOOGLE_CLIENT_ID'] = os.environ.get('GOOGLE_CLIENT_ID', "183518295635-devpot1v7r6v8902r0d53vdqqatjeu7a.apps.googleusercontent.com")
app.config['GOOGLE_CLIENT_SECRET'] = os.environ.get('GOOGLE_CLIENT_SECRET', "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")

oauth = OAuth(app)
oauth.register(name='google', server_metadata_url='https://accounts.google.com/.well-known/openid-configuration', client_kwargs={'scope': 'openid email profile'})

GROQ_API_KEY = os.environ.get('GROQ_API_KEY', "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")
cliente = Groq(api_key=GROQ_API_KEY)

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
            <div>__NGBAR__</div>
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
        .spaces{width:min(100%,720px);margin:0 auto auto;display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:clamp(12px,2.5vw,26px)}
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
        .sky canvas{position:absolute;inset:0;display:block}
        .space-card{backdrop-filter:blur(5px);-webkit-backdrop-filter:blur(5px);background:rgba(8,18,46,.40)!important}
        .space-card:hover{background:rgba(20,40,84,.5)!important;box-shadow:0 0 34px rgba(159,205,255,.28)}
        .intro h1,.intro p{text-shadow:0 2px 14px rgba(0,0,20,.7)}
        @media(prefers-reduced-motion:reduce){*,*:before,*:after{animation:none!important;transition:none!important}.shooting-star{display:none}}
    </style>
</head>
<body>
    <div id="loading-screen">
      <div class="petalos-container"><div class="petalo"></div><div class="petalo"></div><div class="petalo"></div><div class="petalo"></div><div class="petalo"></div><div class="petalo"></div><div class="petalo"></div><div class="petalo"></div></div>
      <div class="texto-porcentaje" id="texto-porcentaje">0%</div><div class="barra-carga-container"><div class="barra-carga" id="mi-barra"></div></div>
    </div>
    <div class="sky" aria-hidden="true"><canvas id="skycv"></canvas></div>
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
                    <a href="/perfil">Mi perfil</a><a href="/logout">Cerrar sesión</a>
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
            <a class="space-card" href="/nakano-academy" aria-label="Entrar a Nakano Academy">
                <span class="space-icon"><svg viewBox="0 0 48 48"><path d="m4 17 20-10 20 10-20 10L4 17Z"/><path d="M12 22v11c7 6 17 6 24 0V22M44 18v13"/><path d="M18 39h12"/></svg></span>
                <h2>NAKANO ACADEMY</h2>
            </a>
        </nav>
        <a class="profile-footer" href="/perfil" id="profileFooter"><span class="avatar">{% if avatar_url %}<img src="{{ avatar_url }}" alt="Avatar">{% else %}{{ user_name[:1]|upper }}{% endif %}</span><span>Mi perfil</span></a>
        <div class="hint">Elige uno de los dos espacios para continuar</div>
    </main>
    <script>{{ scene_js|safe }}</script>
    <script>
        (() => {
            const loading=document.getElementById('loading-screen'),bar=document.getElementById('mi-barra'),label=document.getElementById('texto-porcentaje');
            let pct=0;const tick=setInterval(()=>{pct=Math.min(100,pct+Math.ceil(Math.random()*7));bar.style.width=pct+'%';label.textContent=pct+'%';if(pct>=100){clearInterval(tick);setTimeout(()=>loading.classList.add('hidden'),250)}},75);
            try { NakanoScene('skycv', 'night'); } catch (e) { console.log('Cielo:', e); }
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
    return render_template_string(HTML_SELECTOR, user_name=user_name, user_email=user_email, avatar_url=avatar_url, scene_js=NG_SCENE_JS)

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
    try:
        _u = session.get('user')
        user_name = str(_u.get('name') or _u.get('email') or 'Usuario') if isinstance(_u, dict) else str(_u or 'Usuario')
        if not session.get('user_id') and isinstance(_u, dict):
            session['user_id'] = _u.get('email')
        is_admin = (session.get('user_id') == ADMIN_EMAIL)
        reportes_nuevos = len([r for r in REPORTES_USUARIOS if not r.get('leido')])
        csrf_token = generate_csrf()
        _barra = ng_topbar('ai')
    except Exception:
        import traceback; traceback.print_exc()
        session.clear()
        return redirect(url_for('login'))
    try:
        html_ai = HTML.replace('__NGBAR__', _barra).replace('</body>', NG_AI_DARK + '</body>')
        return render_template_string(html_ai, user_name=user_name, is_admin=is_admin, reportes_nuevos=reportes_nuevos, csrf_token=csrf_token)
    except Exception as _e:
        import traceback; traceback.print_exc()
        return ('<meta charset="utf-8"><body style="font-family:Arial;padding:30px"><h2>No pude abrir Nakano AI</h2>'
                '<p>Detalle técnico: ' + escape(repr(_e)[:300]) + '</p><p><a href="/selector">← Volver al selector</a></p></body>'), 500

@app.route('/login')
def login():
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
# NAKANO: PERFIL Y NAKANO ACADEMY (solo exámenes)
# Persistencia SQLite. En Render gratis el disco se borra al redeplegar (el historial se reinicia).
# ==========================================
import sqlite3
from uuid import uuid4
import random as _rnd

NAKANO_DB = os.environ.get('NAKANO_DB', 'nakano_genesis.db')

def ng_db():
    con = sqlite3.connect(NAKANO_DB, timeout=20)
    con.row_factory = sqlite3.Row
    return con

def ng_init_db():
    with ng_db() as con:
        con.executescript('''
        CREATE TABLE IF NOT EXISTS ng_exams(id TEXT PRIMARY KEY, uid TEXT NOT NULL, subject TEXT NOT NULL, topic TEXT NOT NULL, days INTEGER NOT NULL DEFAULT 1, secs INTEGER NOT NULL DEFAULT 60, qs TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'open', score INTEGER NOT NULL DEFAULT 0, total INTEGER NOT NULL DEFAULT 0, coins INTEGER NOT NULL DEFAULT 0, created REAL NOT NULL, finished REAL, detail TEXT);
        ''')
ng_init_db()

def ng_uid():
    return str(session.get('user_id') or '')

def ng_safe(t):
    """Texto seguro para meter dentro de plantillas Jinja."""
    return escape(str(t)).replace('{', '&#123;').replace('}', '&#125;')

NG_BASE = '''<style>
*{box-sizing:border-box}body{margin:0;background:radial-gradient(circle at top,#17345a,#071426 65%);color:#f3f7ff;font-family:Segoe UI,Arial,sans-serif;min-height:100vh}a{color:#b9dcff}button,input,select,textarea{font:inherit}button{cursor:pointer;border:1px solid #8dbce9;background:#17385d;color:white;border-radius:10px;padding:10px 14px}button:hover{background:#24517e}button:disabled{opacity:.6;cursor:wait}
.wrap{max-width:1050px;margin:0 auto;padding:18px 18px 60px}
.top{display:flex;align-items:center;justify-content:space-between;gap:12px;margin-bottom:18px;flex-wrap:wrap}.top h2{margin:0}
.panel{background:#0e2440cc;border:1px solid #3d6491;border-radius:16px;padding:20px;margin:0 0 18px}
.panel h2,.panel h3{margin-top:0}
.item{border:1px solid #3d6491;border-radius:12px;padding:14px;margin:10px 0;background:#0a1c33}.item h3{margin:0 0 6px;font-size:1rem}
.muted{color:#a9bfd9}.row{display:flex;gap:12px;flex-wrap:wrap;align-items:flex-end}.row label{flex:1;min-width:150px}
label{display:block;margin:8px 0;font-size:.92rem;color:#cfe0f5}
input,select,textarea{width:100%;margin-top:4px;padding:10px;border-radius:10px;border:1px solid #4d79a8;background:#081a30;color:#fff}input[type=checkbox]{width:auto;margin-right:8px}
.pill{display:inline-block;padding:6px 12px;border:1px solid #6b93bf;border-radius:999px;text-decoration:none}
.stats{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:12px}.stat{border:1px solid #3d6491;border-radius:12px;padding:12px;text-align:center;background:#0a1c33}.stat b{display:block;font-size:1.6rem}
.bar{height:8px;border-radius:6px;background:#1b3552;overflow:hidden}.bar i{display:block;height:100%;background:#4aa3df}
.tabs{display:flex;gap:8px;flex-wrap:wrap;margin-bottom:12px}.tabs button.on{background:#2a7a4b;color:#fff;border-color:#8fe0ae}button.ghost{background:transparent;padding:6px 10px}button.alt{background:#5b3f8a;border-color:#b79be0;color:#fff}
@media(max-width:600px){.wrap{padding:12px 12px 50px}}
</style>'''

NG_BAR_CSS = '''<style>
.ngbar{display:flex;justify-content:flex-end;align-items:center;gap:10px;position:relative;z-index:50}
.ngbar .ng-gear{width:42px;height:42px;border-radius:50%;border:1px solid #aac9e8;background:#102844;color:#fff;font-size:21px;cursor:pointer;padding:0;display:grid;place-items:center}
.ngbar .ng-prof{display:flex;align-items:center;gap:9px;padding:5px 12px 5px 5px;border:1px solid rgba(204,226,255,.55);border-radius:999px;background:transparent;color:inherit;cursor:pointer}
.ngbar .ng-av{width:34px;height:34px;border-radius:50%;overflow:hidden;display:grid;place-items:center;border:1px solid rgba(218,235,255,.8);background:rgba(255,255,255,.1);font-weight:800;color:inherit;flex:none}
.ngbar .ng-av img{width:100%;height:100%;object-fit:cover}
.ngbar .ng-name{font-size:.88rem;max-width:150px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.ngbar .ng-menu{display:none;position:absolute;right:0;top:50px;width:236px;padding:12px;border:1px solid rgba(204,226,255,.4);border-radius:14px;background:rgba(5,17,34,.97);box-shadow:0 14px 36px rgba(0,0,0,.4);color:#fff;text-align:left}
.ngbar .ng-menu.open{display:block}
.ngbar .ng-menu a,.ngbar .ng-menu button.ng-it{display:block;width:100%;text-align:left;text-decoration:none;color:#fff;background:transparent;padding:9px 10px;border:1px solid rgba(204,226,255,.25);border-radius:9px;margin-top:6px;font-size:.88rem;cursor:pointer}
.ngbar .ng-menu a:hover,.ngbar .ng-menu button.ng-it:hover{background:rgba(255,255,255,.1)}
.ngbar .ng-menu small{display:block;color:#b9cbe3;overflow-wrap:anywhere;margin-bottom:6px}
.ngbar .ng-menu .ng-sep{height:1px;background:rgba(204,226,255,.2);margin:8px 0 2px}
.ngbar .ng-badge{background:#e53935;color:#fff;border-radius:10px;padding:1px 7px;font-size:.72rem;margin-left:6px}
@media(max-width:520px){.ngbar .ng-name{display:none}.ngbar .ng-prof{padding:4px}}
html[data-theme=light] .ngbar .ng-gear{background:#e0f0ff;color:#12324f}
html[data-theme=light] .ngbar .ng-prof{color:#12324f;border-color:#4aa3df}
html[data-theme=light] .ngbar .ng-menu{background:#fff;color:#12324f;border-color:#9cc7ea}
html[data-theme=light] .ngbar .ng-menu a,html[data-theme=light] .ngbar .ng-menu button.ng-it{color:#12324f;border-color:#bcd9f0}
html[data-theme=light] .ngbar .ng-menu small{color:#53708a}
</style>'''

def ng_topbar(modo='plain'):
    """Barra de arriba a la derecha: tuerquita + nombre con foto de Google (igual que en el selector)."""
    u = session.get('user') or {}
    if not isinstance(u, dict): u = {'name': str(u)}
    nombre = str(u.get('name') or u.get('email') or 'Usuario')
    correo = str(u.get('email') or '')
    foto = str(u.get('picture') or '')
    inicial = ng_safe(nombre[:1].upper() or 'U')
    av = f'<img src="{ng_safe(foto)}" alt="" referrerpolicy="no-referrer">' if foto.startswith('http') else inicial
    es_admin = (session.get('user_id') == ADMIN_EMAIL)
    n_rep = len([r for r in REPORTES_USUARIOS if not r.get('leido')]) if es_admin else 0
    items = ''
    if modo == 'ai':
        items += '<button type="button" class="ng-it" onclick="abrirModal();ngCerrar()">🔄 Cambiar hermana</button>'
        items += '<button type="button" class="ng-it" onclick="abrirModalReporte();ngCerrar()">⚠️ Reportar un problema</button>'
    else:
        items += '<a href="/configuracion">⚠️ Reportar un problema</a>'
    items += '<a href="/perfil">👤 Mi perfil</a><a href="/selector">🏠 Cambiar de espacio</a>'
    if es_admin:
        badge = f'<span class="ng-badge">{n_rep}</span>' if n_rep else ''
        items += f'<a href="/admin">🛠️ Panel de administración{badge}</a>'
    items += ('<div class="ng-sep"></div>'
              '<button type="button" class="ng-it" onclick="ngTema(\'light\')">☀️ Modo claro</button>'
              '<button type="button" class="ng-it" onclick="ngTema(\'dark\')">🌙 Modo oscuro</button>'
              '<div class="ng-sep"></div><a href="/logout">🚪 Cambiar cuenta</a>')
    html = (NG_BAR_CSS +
        '<div class="ngbar" id="ngbar"><button type="button" class="ng-gear" id="ngGear" aria-label="Configuración" title="Configuración">⚙️</button>'
        f'<button type="button" class="ng-prof" id="ngProf" aria-label="Mi cuenta"><span class="ng-av">{av}</span><span class="ng-name">{ng_safe(nombre)}</span><span aria-hidden="true">⌄</span></button>'
        f'<div class="ng-menu" id="ngMenuGear">{items}</div>'
        f'<div class="ng-menu" id="ngMenuProf"><b>{ng_safe(nombre)}</b><small>{ng_safe(correo)}</small><a href="/perfil">👤 Mi perfil</a><a href="/logout">🚪 Cerrar sesión</a></div></div>'
        '<script>(function(){var d=document.documentElement;try{var t=localStorage.getItem("nakanoTheme");if(t)d.dataset.theme=t}catch(e){}'
        'window.ngTema=function(t){d.dataset.theme=t;try{localStorage.setItem("nakanoTheme",t)}catch(e){}ngCerrar()};'
        'window.ngCerrar=function(){document.getElementById("ngMenuGear").classList.remove("open");document.getElementById("ngMenuProf").classList.remove("open")};'
        'function tog(btn,id,otro){document.getElementById(btn).addEventListener("click",function(e){e.stopPropagation();var m=document.getElementById(id),o=document.getElementById(otro);o.classList.remove("open");m.classList.toggle("open")})}'
        'tog("ngGear","ngMenuGear","ngMenuProf");tog("ngProf","ngMenuProf","ngMenuGear");'
        'document.addEventListener("click",function(e){if(!e.target.closest("#ngbar"))ngCerrar()})})();</script>')
    return html

NG_AI_DARK = '''<style>
html[data-theme=dark] body{background:#0b1624}
html[data-theme=dark] .main-chat{background:#101c2e}
html[data-theme=dark] .chat-header{border-bottom-color:#24364d;color:#8fc3ee}
html[data-theme=dark] .sidebar{background:linear-gradient(180deg,#14263d 0%,#0e1c2e 100%)}
html[data-theme=dark] .profile-header h2,html[data-theme=dark] .history-title{color:#8fc3ee}
html[data-theme=dark] .chat-history-item{background:#16263b;color:#d7e6f7;border-color:#24364d}
html[data-theme=dark] .chat-history-item:hover{background:#1d3452}
html[data-theme=dark] .mensaje-miku{background:#16263b;color:#e6f0ff;border-color:#24364d}
html[data-theme=dark] .mensaje-miku b{color:#8fc3ee}
html[data-theme=dark] .input-area{background:#0d192a;border-top-color:#24364d}
html[data-theme=dark] .input-area input[type=text],html[data-theme=dark] .input-area textarea{background:#16263b;color:#e6f0ff;border-color:#2c4666}
html[data-theme=dark] .switch-btn{background:#16263b;color:#8fc3ee}
html[data-theme=dark] .menu-btn{color:#8fc3ee}
html[data-theme=dark] .md-heading{color:#8fc3ee}
html[data-theme=dark] .ngbar .ng-prof{color:#e6f0ff}
</style>'''

NG_SCENE_JS = r'''(function(){
'use strict';
var TAU=Math.PI*2;
function rnd(a,b){return a+Math.random()*(b-a)}
function clamp(v,a,b){return v<a?a:v>b?b:v}
function lerp(a,b,t){return a+(b-a)*t}
function smooth(a,b,x){var t=clamp((x-a)/(b-a),0,1);return t*t*(3-2*t)}
function hx(c){return [parseInt(c.substr(1,2),16),parseInt(c.substr(3,2),16),parseInt(c.substr(5,2),16)]}
function mix(a,b,t){return [lerp(a[0],b[0],t),lerp(a[1],b[1],t),lerp(a[2],b[2],t)]}
function rgba(c,a){return 'rgba('+(c[0]|0)+','+(c[1]|0)+','+(c[2]|0)+','+(a==null?1:a)+')'}
function seeded(s){return function(){s|=0;s=s+0x6D2B79F5|0;var t=Math.imul(s^s>>>15,1|s);t=t+Math.imul(t^t>>>7,61|t)^t;return((t^t>>>14)>>>0)/4294967296}}

function Scene(cv,mode,opts){
  opts=opts||{};
  var ctx=cv.getContext('2d');
  var W=0,H=0,DPR=1,mobile=false,reduce=false;
  try{reduce=window.matchMedia('(prefers-reduced-motion: reduce)').matches}catch(e){}
  var calm=!!opts.calm;
  var forced=null;
  try{var q=new URLSearchParams(location.search).get('hora');if(q!==null&&q!=='')forced=parseFloat(q)}catch(e){}
  var mouse={x:0,y:0,tx:0,ty:0};
  var stars=[],shoots=[],birds=[],flies=[],petals=[],clouds=[],consts=[];
  var bg=null,tree=null,moonSpr=null;
  var T=0,last=0,nextShoot=1.5,nextBird=3,nextConst=2,running=true,rafId=0;

  function hourNow(){
    if(forced!==null&&!isNaN(forced))return forced;
    var d=new Date();return d.getHours()+d.getMinutes()/60+d.getSeconds()/3600;
  }

  function resize(){
    DPR=Math.min(window.devicePixelRatio||1,1.5);
    W=window.innerWidth;H=window.innerHeight;
    mobile=W<700;
    cv.width=Math.round(W*DPR);cv.height=Math.round(H*DPR);
    cv.style.width=W+'px';cv.style.height=H+'px';
    ctx.setTransform(DPR,0,0,DPR,0,0);
    build();
    if(reduce)frame(0,true);
  }

  /* ---------- utilidades de dibujo compartidas ---------- */
  function ridge(c,baseY,amp,seed,freq){
    var r=seeded(seed),p=[];
    var a1=r()*6,a2=r()*6,a3=r()*6;
    c.beginPath();c.moveTo(-10,H+10);
    for(var x=-10;x<=W+10;x+=6){
      var y=baseY+Math.sin(x*freq+a1)*amp+Math.sin(x*freq*2.3+a2)*amp*.5+Math.sin(x*freq*5.1+a3)*amp*.22;
      c.lineTo(x,y);
    }
    c.lineTo(W+10,H+10);c.closePath();
  }
  function ridgeY(x,baseY,amp,seed,freq){
    var r=seeded(seed);var a1=r()*6,a2=r()*6,a3=r()*6;
    return baseY+Math.sin(x*freq+a1)*amp+Math.sin(x*freq*2.3+a2)*amp*.5+Math.sin(x*freq*5.1+a3)*amp*.22;
  }
  function glow(c,x,y,r,col,a){
    var g=c.createRadialGradient(x,y,0,x,y,r);
    g.addColorStop(0,rgba(col,a));g.addColorStop(.4,rgba(col,a*.35));g.addColorStop(1,rgba(col,0));
    c.fillStyle=g;c.beginPath();c.arc(x,y,r,0,TAU);c.fill();
  }
  function drawBird(c,b,col){
    var s=10*b.size,f=Math.sin(b.phase);
    c.save();c.translate(b.x,b.y);
    c.strokeStyle=col;c.lineWidth=Math.max(1.1,1.7*b.size);c.lineCap='round';c.lineJoin='round';
    c.beginPath();
    c.moveTo(-s,-f*s*.62);c.quadraticCurveTo(-s*.5,-s*.38*(0.4+f*.6)-s*.1,0,0);
    c.quadraticCurveTo(s*.5,-s*.38*(0.4+f*.6)-s*.1,s,-f*s*.62);
    c.stroke();c.restore();
  }
  function spawnBirds(yMin,yMax){
    var dir=Math.random()<.5?1:-1,size=rnd(.7,1.5)*(mobile?.8:1);
    var y=rnd(yMin,yMax)*H,n=Math.random()<.4?1:(3+Math.floor(Math.random()*5));
    var sp=rnd(50,100)*(.6+size*.4)*(dir);
    var x0=dir>0?-40:W+40;
    for(var i=0;i<n;i++){
      var rank=Math.ceil(i/2),side=i%2?1:-1;
      birds.push({x:x0-dir*rank*26*size,y:y+(i?side*rank*11*size:0),vx:sp*(1+rnd(-.04,.04)),size:size,phase:rnd(0,TAU),fs:rnd(7,10),bob:rnd(0,TAU)});
    }
  }
  function spawnShoot(x,y,delay){
    var dir=Math.random()<.5?1:-1;
    var a=rnd(.22,1.15),sp=rnd(650,1100);
    shoots.push({x:x==null?rnd(-.05,1.05)*W:x,y:y==null?rnd(0,.55)*H:y,vx:dir*Math.cos(a)*sp,vy:Math.sin(a)*sp,len:rnd(110,260),age:-(delay||0),dur:rnd(.7,1.3),w:rnd(1.3,2.4),hue:Math.random()<.25?[255,225,170]:(Math.random()<.3?[190,225,255]:[255,255,255])});
  }
  function drawShoot(c,s){
    if(s.age<0)return;
    var p=s.age/s.dur;if(p>1)return;
    var hx_=s.x+s.vx*s.age,hy_=s.y+s.vy*s.age;
    var sp=Math.sqrt(s.vx*s.vx+s.vy*s.vy),ux=s.vx/sp,uy=s.vy/sp;
    var a=Math.sin(Math.min(1,p*1.15)*Math.PI);
    a=Math.pow(clamp(a,0,1),.7);
    var tx=hx_-ux*s.len,ty=hy_-uy*s.len;
    var g=c.createLinearGradient(hx_,hy_,tx,ty);
    g.addColorStop(0,rgba(s.hue,a));g.addColorStop(.25,rgba(s.hue,a*.45));g.addColorStop(1,rgba(s.hue,0));
    c.strokeStyle=g;c.lineWidth=s.w;c.lineCap='round';
    c.beginPath();c.moveTo(hx_,hy_);c.lineTo(tx,ty);c.stroke();
    glow(c,hx_,hy_,9+s.w*3,s.hue,a*.9);
  }
  function stepShoots(dt,allow,rate){
    if(allow){
      nextShoot-=dt;
      if(nextShoot<=0){
        if(Math.random()<.2){var n=3+Math.floor(Math.random()*3);for(var i=0;i<n;i++)spawnShoot(null,null,i*rnd(.15,.5))}
        else spawnShoot();
        nextShoot=rnd(1.6,4.2)*rate;
      }
    }
    for(var i=shoots.length-1;i>=0;i--){shoots[i].age+=dt;if(shoots[i].age>shoots[i].dur)shoots.splice(i,1)}
  }
  function stepBirds(dt,allow,yMin,yMax){
    if(allow){
      nextBird-=dt;
      if(nextBird<=0){spawnBirds(yMin,yMax);nextBird=rnd(6,13)}
    }
    for(var i=birds.length-1;i>=0;i--){
      var b=birds[i];b.x+=b.vx*dt;b.phase+=b.fs*dt;b.bob+=dt;b.y+=Math.sin(b.bob*1.3)*.22;
      if(b.x<-140||b.x>W+140)birds.splice(i,1);
    }
  }

  /* ---------- ESCENA NOCHE (selector) ---------- */
  function buildNight(){
    var c=document.createElement('canvas');c.width=Math.round(W*DPR);c.height=Math.round(H*DPR);
    var g=c.getContext('2d');g.setTransform(DPR,0,0,DPR,0,0);
    var r=seeded(7);
    var sky=g.createLinearGradient(0,0,0,H);
    sky.addColorStop(0,'#01030d');sky.addColorStop(.35,'#071230');sky.addColorStop(.7,'#141a4e');sky.addColorStop(.9,'#2d2466');sky.addColorStop(1,'#4a2f7a');
    g.fillStyle=sky;g.fillRect(0,0,W,H);
    /* nebulosas */
    glow(g,W*.22,H*.30,Math.max(W,H)*.34,[120,70,190],.20);
    glow(g,W*.70,H*.52,Math.max(W,H)*.30,[30,140,180],.14);
    glow(g,W*.46,H*.16,Math.max(W,H)*.26,[190,70,130],.12);
    glow(g,W*.88,H*.18,Math.max(W,H)*.22,[80,90,200],.14);
    /* via lactea */
    var x1=-W*.05,y1=H*.78,x2=W*1.05,y2=H*.06,dx=x2-x1,dy=y2-y1,L=Math.sqrt(dx*dx+dy*dy),nx=-dy/L,ny=dx/L;
    for(var i=0;i<9;i++){var t=i/8;glow(g,x1+dx*t+nx*rnd(-20,20),y1+dy*t+ny*rnd(-20,20),Math.max(W,H)*.19,i%2?[170,190,255]:[255,215,230],.085)}
    var nd=mobile?1300:2600;
    for(var k=0;k<nd;k++){
      var t2=r(),off=(r()+r()+r()-1.5)*Math.max(W,H)*.13;
      var px=x1+dx*t2+nx*off,py=y1+dy*t2+ny*off;
      var a=(1-Math.min(1,Math.abs(off)/(Math.max(W,H)*.2)))*(.25+r()*.55);
      g.fillStyle='rgba('+(200+r()*55|0)+','+(205+r()*50|0)+',255,'+a.toFixed(3)+')';
      g.fillRect(px,py,r()<.1?1.6:.9,r()<.1?1.6:.9);
    }
    /* montañas */
    var u=H/800;
    var layers=[[.80,46*u,11,.0042,'#1a1f52','#0d1236',.22],[.855,40*u,23,.0061,'#121540','#080c26',.0],[.92,30*u,31,.0088,'#0a0e2a','#04061a',.0]];
    layers.forEach(function(L,idx){
      var by=H*L[0];
      var gr=g.createLinearGradient(0,by-L[1]*1.5,0,H);gr.addColorStop(0,L[4]);gr.addColorStop(1,L[5]);
      ridge(g,by,L[1],L[2],L[3]);g.fillStyle=gr;g.fill();
      if(idx===0){ /* borde iluminado por la luna */
        g.strokeStyle='rgba(170,190,255,.18)';g.lineWidth=1.2;g.beginPath();
        for(var x=-10;x<=W+10;x+=6){var y=ridgeY(x,by,L[1],L[2],L[3]);if(x===-10)g.moveTo(x,y);else g.lineTo(x,y)}
        g.stroke();
      }
    });
    /* pinos en primer plano */
    var by3=H*.92,pr=seeded(99);
    for(var x=-6;x<W+10;x+=10+pr()*16){
      var yb=ridgeY(x,by3,30*u,31,.0088)+4,h=(18+pr()*34)*u,w=h*.36;
      g.fillStyle=pr()<.5?'#03050f':'#050818';
      for(var tier=0;tier<3;tier++){
        var ty=yb-h*(tier*.3),tw=w*(1-tier*.22),th=h*.52;
        g.beginPath();g.moveTo(x-tw,ty);g.lineTo(x,ty-th);g.lineTo(x+tw,ty);g.closePath();g.fill();
      }
      g.fillRect(x-1,yb-2,2,6*u);
    }
    /* bruma baja */
    var mg=g.createLinearGradient(0,H*.74,0,H*.94);mg.addColorStop(0,'rgba(150,140,230,0)');mg.addColorStop(.6,'rgba(150,140,230,.10)');mg.addColorStop(1,'rgba(150,140,230,0)');
    g.fillStyle=mg;g.fillRect(0,H*.74,W,H*.2);
    bg=c;
    /* luna */
    var R=clamp(Math.min(W,H)*.075,32,78),sp=document.createElement('canvas'),S=Math.ceil(R*9);
    sp.width=S;sp.height=S;var m=sp.getContext('2d'),cx=S/2,cy=S/2;
    glow(m,cx,cy,R*4.4,[170,190,255],.35);glow(m,cx,cy,R*2.2,[255,248,225],.35);
    var mg2=m.createRadialGradient(cx-R*.3,cy-R*.3,R*.1,cx,cy,R);
    mg2.addColorStop(0,'#fffdf0');mg2.addColorStop(.7,'#f3efd6');mg2.addColorStop(1,'#d9d4b6');
    m.fillStyle=mg2;m.beginPath();m.arc(cx,cy,R,0,TAU);m.fill();
    var cr=seeded(5);m.save();m.beginPath();m.arc(cx,cy,R,0,TAU);m.clip();
    for(var j=0;j<11;j++){var a2=cr()*TAU,d=cr()*R*.8,rr=R*(.07+cr()*.15);m.fillStyle='rgba(120,115,95,'+(.08+cr()*.1).toFixed(2)+')';m.beginPath();m.arc(cx+Math.cos(a2)*d,cy+Math.sin(a2)*d,rr,0,TAU);m.fill()}
    m.restore();
    moonSpr={c:sp,R:R,S:S};
  }
  function initNight(){
    var n=Math.round(W*H/(mobile?4200:3400));n=clamp(n,140,520);
    stars=[];
    var cols=[[255,255,255],[190,220,255],[255,235,190],[255,205,220]];
    for(var i=0;i<n;i++){
      var big=Math.random()<.07;
      stars.push({x:Math.random()*W,y:Math.random()*H*.86,r:big?rnd(1.3,2.1):rnd(.4,1.2),ph:rnd(0,TAU),sp:rnd(.6,2.4),col:cols[Math.random()<.6?0:1+Math.floor(Math.random()*3)],big:big,z:rnd(.2,1)});
    }
    flies=[];
    for(var k=0;k<(mobile?14:26);k++)flies.push({x:Math.random()*W,y:H*rnd(.78,.97),ph:rnd(0,TAU),sp:rnd(.3,.9),r:rnd(1.2,2.4)});
    consts=[];
    for(var c=0;c<2;c++)newConst(c*7);
  }
  var PATTERNS=[[[0,0],[.5,.35],[1.1,.3],[1.6,.85],[2.2,.7]],[[0,0],[.7,-.3],[1.4,0],[1.1,.9],[.3,.8]],[[0,.4],[.6,0],[1.2,.5],[1.8,.1],[2.3,.6],[1.5,1.1]],[[0,0],[.4,.6],[1,.9],[1.7,.6],[1.9,0]]];
  function newConst(off){
    var p=PATTERNS[Math.floor(Math.random()*PATTERNS.length)],sc=clamp(Math.min(W,H)*.09,45,90)*rnd(.8,1.2);
    var ox=rnd(.05,.7)*W,oy=rnd(.08,.5)*H;
    consts.push({pts:p.map(function(q){return[ox+q[0]*sc,oy+q[1]*sc]}),age:-(off||0),dur:rnd(11,16)});
  }
  function frameNight(dt){
    mouse.x+=(mouse.tx-mouse.x)*.04;mouse.y+=(mouse.ty-mouse.y)*.04;
    ctx.drawImage(bg,0,0,W,H);
    /* estrellas */
    for(var i=0;i<stars.length;i++){
      var s=stars[i],tw=.55+.45*Math.sin(T*s.sp+s.ph),px=s.x+mouse.x*s.z*14,py=s.y+mouse.y*s.z*9;
      var a=clamp(tw,0,1);
      ctx.fillStyle=rgba(s.col,a);
      ctx.beginPath();ctx.arc(px,py,s.r,0,TAU);ctx.fill();
      if(s.big){
        glow(ctx,px,py,s.r*7,s.col,.32*a);
        ctx.strokeStyle=rgba(s.col,.55*a);ctx.lineWidth=.8;ctx.beginPath();
        var L=s.r*6*(.7+.3*a);ctx.moveTo(px-L,py);ctx.lineTo(px+L,py);ctx.moveTo(px,py-L);ctx.lineTo(px,py+L);ctx.stroke();
      }
    }
    /* constelaciones */
    for(var c=consts.length-1;c>=0;c--){
      var k=consts[c];k.age+=dt;if(k.age<0)continue;
      var p=k.age/k.dur;if(p>1){consts.splice(c,1);newConst(0);continue}
      var al=Math.sin(p*Math.PI);al=Math.pow(clamp(al*1.4,0,1),1.2);
      ctx.strokeStyle='rgba(170,200,255,'+(al*.35).toFixed(3)+')';ctx.lineWidth=.9;ctx.beginPath();
      k.pts.forEach(function(q,ix){if(ix)ctx.lineTo(q[0]+mouse.x*8,q[1]+mouse.y*5);else ctx.moveTo(q[0]+mouse.x*8,q[1]+mouse.y*5)});ctx.stroke();
      k.pts.forEach(function(q){glow(ctx,q[0]+mouse.x*8,q[1]+mouse.y*5,7,[200,225,255],al*.8);ctx.fillStyle='rgba(255,255,255,'+(al*.95).toFixed(3)+')';ctx.beginPath();ctx.arc(q[0]+mouse.x*8,q[1]+mouse.y*5,1.6,0,TAU);ctx.fill()});
    }
    /* aurora */
    ctx.save();ctx.globalCompositeOperation='lighter';
    var auroras=[[.20,[60,255,170],.20,1.0],[.27,[90,170,255],.15,1.35],[.17,[200,110,255],.12,.8]];
    auroras.forEach(function(A,ix){
      var top0=H*A[0],hgt=H*.34,col=A[1];
      for(var x=0;x<W;x+=6){
        var wv=Math.sin(x*.0042*A[3]+T*.18*A[3]+ix*2)*H*.05+Math.sin(x*.011+T*.27+ix)*H*.018;
        var amp=.5+.5*Math.sin(x*.0075+T*.33+ix*1.7);amp=Math.pow(amp,1.6);
        var hh=Math.round(hgt*(.35+.65*amp)),y0=Math.round(top0+wv);
        var ag=ctx.createLinearGradient(0,y0,0,y0+hh);
        var al=A[2]*(.35+.65*amp)*(.8+.2*Math.sin(T*.6+ix+x*.01));
        ag.addColorStop(0,rgba(col,0));ag.addColorStop(.18,rgba(col,al));ag.addColorStop(.55,rgba(col,al*.45));ag.addColorStop(1,rgba(col,0));
        ctx.fillStyle=ag;ctx.fillRect(x,y0,6,hh);
      }
    });
    ctx.restore();
    /* luna */
    var mx=W*(mobile?.74:.80)+mouse.x*6,my=H*(mobile?.16:.21)+mouse.y*4;
    var pulse=1+.03*Math.sin(T*.8);
    ctx.globalAlpha=.9+.1*Math.sin(T*.8);ctx.drawImage(moonSpr.c,mx-moonSpr.S/2*pulse,my-moonSpr.S/2*pulse,moonSpr.S*pulse,moonSpr.S*pulse);ctx.globalAlpha=1;
    /* nubes finas que cruzan la luna */
    for(var q=0;q<3;q++){
      var cxp=((T*(5+q*3)+q*W*.4)%(W+500))-250,cyp=H*(.12+q*.13);
      ctx.save();ctx.translate(cxp,cyp);ctx.scale(1,.16);
      var cg=ctx.createRadialGradient(0,0,0,0,0,230);cg.addColorStop(0,'rgba(170,185,240,.11)');cg.addColorStop(1,'rgba(170,185,240,0)');
      ctx.fillStyle=cg;ctx.beginPath();ctx.arc(0,0,230,0,TAU);ctx.fill();ctx.restore();
    }
    /* estrellas fugaces */
    stepShoots(dt,!reduce,1);
    shoots.forEach(function(s){drawShoot(ctx,s)});
    /* aves */
    stepBirds(dt,!reduce,.08,.5);
    birds.forEach(function(b){drawBird(ctx,b,'rgba(10,14,40,.82)')});
    /* luciernagas */
    flies.forEach(function(f){
      f.ph+=dt*f.sp;var x=f.x+Math.sin(f.ph*1.3)*26,y=f.y+Math.cos(f.ph)*14;
      var a=.35+.65*Math.max(0,Math.sin(f.ph*2.1));
      glow(ctx,x,y,f.r*6,[255,220,120],.55*a);ctx.fillStyle='rgba(255,245,200,'+a.toFixed(2)+')';ctx.beginPath();ctx.arc(x,y,f.r*.6,0,TAU);ctx.fill();
    });
  }

  /* ---------- ESCENA CEREZO (Academy) ---------- */
  var SKY=[ [0,'#040818','#101c46'],[4.5,'#0d1a45','#4b3f7a'],[5.75,'#2a3a7a','#f59a6a'],[7,'#5fa3e8','#ffc98f'],[9,'#4aa3f0','#bfe4ff'],[12,'#2f86e6','#a6d8ff'],[15,'#3c8fe0','#bfe0ff'],[17,'#5b86d0','#ffd2a0'],[18,'#4a4f9e','#ff8a5c'],[19,'#2b2d6e','#d2578a'],[20,'#111a4e','#55407f'],[21.5,'#060c26','#17255a'],[24,'#040818','#101c46'] ];
  function skyAt(h){
    for(var i=0;i<SKY.length-1;i++){
      if(h>=SKY[i][0]&&h<=SKY[i+1][0]){
        var t=smooth(SKY[i][0],SKY[i+1][0],h);
        return [mix(hx(SKY[i][1]),hx(SKY[i+1][1]),t),mix(hx(SKY[i][2]),hx(SKY[i+1][2]),t)];
      }
    }
    return [hx(SKY[0][1]),hx(SKY[0][2])];
  }
  function nightK(h){ /* 1 de noche, 0 de dia */
    if(h<5)return 1;if(h<6.6)return 1-smooth(5,6.6,h);
    if(h<18.2)return 0;if(h<20.4)return smooth(18.2,20.4,h);return 1;
  }
  function warmK(h){ /* atardecer/amanecer */
    return Math.max(Math.exp(-Math.pow((h-6.4)/.85,2)),Math.exp(-Math.pow((h-18.1)/1.0,2)));
  }
  var TR=seeded(2024);
  function buildTree(){
    var th=Math.min(H*(mobile?.5:.80),740),tw=th*1.15;
    var sp=document.createElement('canvas');sp.width=Math.round(tw);sp.height=Math.round(th);
    var g=sp.getContext('2d'),r=seeded(31),tips=[],segs=[];
    function branch(x,y,ang,len,wid,depth){
      var x2=x+Math.cos(ang)*len,y2=y+Math.sin(ang)*len;
      segs.push([x,y,x2,y2,wid,depth]);
      if(depth>=3)tips.push([x2,y2,depth]);
      if(depth>=7){tips.push([x2,y2,depth]);return}
      var n=depth<2?2:(r()<.55?3:2);
      for(var i=0;i<n;i++){
        var da=(i-(n-1)/2)*rnd2(.38,.62)+rnd2(-.22,.22);
        branch(x2,y2,ang+da,len*rnd2(.7,.82),wid*.68,depth+1);
      }
    }
    function rnd2(a,b){return a+r()*(b-a)}
    var bx=tw*.46,by=th;
    /* tronco grueso y curvo */
    var trunk=[[bx,by],[bx-th*.02,by-th*.11],[bx+th*.02,by-th*.21],[bx-th*.01,by-th*.29]];
    g.lineCap='round';g.lineJoin='round';
    for(var i=0;i<trunk.length-1;i++){
      var wv=th*.052*(1-i*.16);
      g.strokeStyle='#3b2522';g.lineWidth=wv;g.beginPath();g.moveTo(trunk[i][0],trunk[i][1]);g.lineTo(trunk[i+1][0],trunk[i+1][1]);g.stroke();
    }
    branch(bx-th*.01,by-th*.29,-Math.PI/2-.12,th*.13,th*.034,1);
    branch(bx-th*.01,by-th*.27,-Math.PI/2-.95,th*.125,th*.026,2);
    branch(bx-th*.01,by-th*.25,-Math.PI/2+.9,th*.125,th*.026,2);
    branch(bx-th*.01,by-th*.22,-Math.PI/2-1.35,th*.10,th*.02,3);
    branch(bx-th*.01,by-th*.21,-Math.PI/2+1.3,th*.10,th*.02,3);
    /* ramas */
    segs.sort(function(a,b){return a[5]-b[5]});
    segs.forEach(function(s){
      g.strokeStyle=s[5]<3?'#3b2522':'#4a2f2a';g.lineWidth=Math.max(1,s[4]);g.beginPath();g.moveTo(s[0],s[1]);g.lineTo(s[2],s[3]);g.stroke();
    });
    /* luz en el tronco */
    g.strokeStyle='rgba(255,210,190,.10)';g.lineWidth=th*.012;g.beginPath();g.moveTo(bx-th*.012,by);g.lineTo(bx-th*.02,by-th*.30);g.stroke();
    /* flores */
    var pal=['#ffd6e2','#ffc2d4','#ffb3c9','#ff9fbc','#fff0f5','#ffcadb'];
    var minx=1e9,maxx=-1e9,miny=1e9,maxy=-1e9;
    tips.forEach(function(t){minx=Math.min(minx,t[0]);maxx=Math.max(maxx,t[0]);miny=Math.min(miny,t[1]);maxy=Math.max(maxy,t[1])});
    tips.forEach(function(t){g.fillStyle='rgba(255,170,195,.16)';g.beginPath();g.arc(t[0],t[1],th*rnd2(.07,.11),0,TAU);g.fill()});
    tips.forEach(function(t){
      var cnt=22+((r()*16)|0),R=th*.075;
      for(var k=0;k<cnt;k++){
        var a=r()*TAU,d=Math.sqrt(r())*R,px=t[0]+Math.cos(a)*d,py=t[1]+Math.sin(a)*d*.85,rr=th*(.0075+r()*.011);
        g.fillStyle=pal[(r()*pal.length)|0];g.globalAlpha=.78+r()*.2;
        g.beginPath();g.arc(px,py,rr,0,TAU);g.fill();
        if(r()<.3){g.globalAlpha=.9;g.fillStyle='#e0587f';g.beginPath();g.arc(px,py,rr*.22,0,TAU);g.fill()}
      }
    });
    /* relleno para que la copa quede llena y redonda */
    var ccx=(minx+maxx)/2,ccy=(miny+maxy)/2,crx=(maxx-minx)/2,cry=(maxy-miny)/2;
    for(var f=0;f<(mobile?220:420);f++){
      var fa=r()*TAU,fd=Math.sqrt(r()),fx=ccx+Math.cos(fa)*crx*fd*1.02,fy=ccy+Math.sin(fa)*cry*fd*1.05,near=false;
      for(var ti=0;ti<tips.length;ti+=3){var ddx=tips[ti][0]-fx,ddy=tips[ti][1]-fy;if(ddx*ddx+ddy*ddy<th*th*.011){near=true;break}}
      if(!near)continue;
      var frr=th*(.009+r()*.012);g.fillStyle=pal[(r()*pal.length)|0];g.globalAlpha=.8+r()*.18;g.beginPath();g.arc(fx,fy,frr,0,TAU);g.fill();
    }
    g.globalAlpha=1;
    /* variantes de luz */
    function tinted(col){
      var c=document.createElement('canvas');c.width=sp.width;c.height=sp.height;var x=c.getContext('2d');
      x.drawImage(sp,0,0);x.globalCompositeOperation='source-atop';x.fillStyle=col;x.fillRect(0,0,c.width,c.height);return c;
    }
    tree={day:sp,warm:tinted('rgba(255,130,60,.30)'),night:tinted('rgba(18,28,90,.62)'),w:tw,h:th,
      bx:bx,by:by,cx:(minx+maxx)/2,cy:(miny+maxy)/2,rx:(maxx-minx)/2,ry:(maxy-miny)/2,miny:miny};
    clouds=[];
    for(var i2=0;i2<(mobile?4:7);i2++)clouds.push({x:Math.random()*W,y:H*rnd(.05,.36),s:rnd(.7,1.5),v:rnd(5,13),seed:i2+3});
    petals=[];
    var np=calm?(mobile?16:30):(mobile?30:62);
    for(var p=0;p<np;p++)petals.push(newPetal(true));
    flies=[];for(var f=0;f<(mobile?12:24);f++)flies.push({x:Math.random()*W,y:H*rnd(.72,.95),ph:rnd(0,TAU),sp:rnd(.3,.9),r:rnd(1.2,2.4)});
  }
  function treePos(){
    var s=tree.h,x=W*(mobile?.66:.76)-tree.bx,y=H*.90-tree.by+tree.h*.0;
    return {x:x,y:H*.92-tree.h};
  }
  function newPetal(init){
    var tp=treePos();
    var fromTree=Math.random()<.65;
    var x,y;
    if(fromTree){x=tp.x+tree.cx+rnd(-1,1)*tree.rx;y=tp.y+tree.cy+rnd(-.5,.8)*tree.ry}
    else{x=Math.random()*W*1.1-W*.05;y=-20}
    if(init){y=Math.random()*H*.85}
    return {x:x,y:y,s:rnd(4,9.5)*(mobile?.85:1),rot:rnd(0,TAU),vr:rnd(-1.4,1.4),vy:rnd(16,38),sw:rnd(14,48),sf:rnd(.5,1.4),ph:rnd(0,TAU),ground:H*rnd(.86,.985),rest:0,col:Math.random()<.5?[255,196,214]:(Math.random()<.5?[255,220,232]:[255,170,195])};
  }
  function drawPetal(c,p,a){
    c.save();c.translate(p.x,p.y);c.rotate(p.rot);c.scale(1,.62+.38*Math.abs(Math.sin(p.rot*.5+p.ph)));
    c.fillStyle=rgba(p.col,a);
    c.beginPath();c.moveTo(0,-p.s);c.bezierCurveTo(p.s*.9,-p.s*.7,p.s*.8,p.s*.6,0,p.s);c.bezierCurveTo(-p.s*.8,p.s*.6,-p.s*.9,-p.s*.7,0,-p.s);c.fill();
    c.restore();
  }
  function drawCloud(c,cl,col,a){
    var r=seeded(cl.seed);
    for(var i=0;i<6;i++){
      var ox=(i-2.5)*30*cl.s+(r()-.5)*14,oy=(r()-.5)*(i%2?16:8)*cl.s-(i===2||i===3?9*cl.s:0),rr=(26+r()*22)*cl.s;
      var g=c.createRadialGradient(cl.x+ox,cl.y+oy,0,cl.x+ox,cl.y+oy,rr);
      g.addColorStop(0,rgba(col,a));g.addColorStop(.6,rgba(col,a*.75));g.addColorStop(1,rgba(col,0));
      c.fillStyle=g;c.beginPath();c.arc(cl.x+ox,cl.y+oy,rr,0,TAU);c.fill();
    }
  }
  function frameCherry(dt){
    var h=hourNow(),sk=skyAt(h),nk=nightK(h),wk=warmK(h),day=1-nk;
    var hor=H*.80;
    /* cielo */
    var g=ctx.createLinearGradient(0,0,0,hor+H*.05);
    g.addColorStop(0,rgba(sk[0],1));g.addColorStop(1,rgba(sk[1],1));
    ctx.fillStyle=g;ctx.fillRect(0,0,W,H);
    /* estrellas */
    if(nk>.02){
      for(var i=0;i<stars.length;i++){
        var s=stars[i];if(s.y>hor*.95)continue;
        var tw=.5+.5*Math.sin(T*s.sp+s.ph);
        ctx.fillStyle=rgba(s.col,clamp(tw,0,1)*nk*(s.y>hor*.6?.5:1));ctx.beginPath();ctx.arc(s.x,s.y,s.r,0,TAU);ctx.fill();
        if(s.big&&nk>.4){glow(ctx,s.x,s.y,s.r*6,s.col,.25*nk*tw)}
      }
    }
    /* sol */
    if(h>5.6&&h<18.6){
      var p=(h-5.7)/12.8,sx=W*(.08+.84*p),sy=hor+H*.02-Math.sin(Math.PI*p)*H*.62;
      var alt=Math.sin(Math.PI*p),sc=mix(hx('#ff7a3c'),hx('#fff6c8'),smooth(0,.55,alt));
      glow(ctx,sx,sy,Math.max(W,H)*.32,sc,.30+.15*alt);
      glow(ctx,sx,sy,Math.max(W,H)*.12,[255,240,200],.55);
      ctx.fillStyle=rgba(mix(sc,[255,255,245],.5),1);ctx.beginPath();ctx.arc(sx,sy,Math.min(W,H)*.042,0,TAU);ctx.fill();
    }
    /* luna llena */
    if(h>=17.9||h<5.9){
      var hh=h<6?h+24:h,pm=(hh-18)/11.9,mx=W*(.08+.84*pm),my=hor+H*.02-Math.sin(Math.PI*pm)*H*.60;
      var fadeM=h>=17.9&&h<19.5?smooth(17.9,19.5,h):(h<5.9&&h>4.8?1-smooth(4.8,5.9,h):1);
      var R=clamp(Math.min(W,H)*.06,28,64);
      ctx.globalAlpha=fadeM;
      glow(ctx,mx,my,R*5,[170,190,255],.30);glow(ctx,mx,my,R*2.3,[255,248,225],.35);
      var mg=ctx.createRadialGradient(mx-R*.3,my-R*.3,R*.1,mx,my,R);mg.addColorStop(0,'#fffdf0');mg.addColorStop(.7,'#f3efd6');mg.addColorStop(1,'#d5d0b0');
      ctx.fillStyle=mg;ctx.beginPath();ctx.arc(mx,my,R,0,TAU);ctx.fill();
      var cr=seeded(5);ctx.save();ctx.beginPath();ctx.arc(mx,my,R,0,TAU);ctx.clip();
      for(var j=0;j<10;j++){var a2=cr()*TAU,d=cr()*R*.8,rr=R*(.07+cr()*.14);ctx.fillStyle='rgba(120,115,95,'+(.08+cr()*.1).toFixed(2)+')';ctx.beginPath();ctx.arc(mx+Math.cos(a2)*d,my+Math.sin(a2)*d,rr,0,TAU);ctx.fill()}
      ctx.restore();ctx.globalAlpha=1;
    }
    /* estrellas fugaces (solo de noche) */
    stepShoots(dt,nk>.6&&!reduce,1.6);
    if(nk>.3)shoots.forEach(function(s){drawShoot(ctx,s)});
    /* nubes */
    var cc=mix(mix([255,255,255],[255,170,130],wk),[70,80,140],nk);
    clouds.forEach(function(cl){cl.x+=cl.v*dt;if(cl.x>W+220)cl.x=-220;drawCloud(ctx,cl,cc,.55*(1-.45*nk))});
    /* colinas */
    var farC=mix(mix(hx('#8fbfb0'),hx('#a3b8c9'),.0),hx('#1c3050'),nk),nearC=mix(hx('#6fb08a'),hx('#14304a'),nk);
    farC=mix(farC,[210,120,120],wk*.22);nearC=mix(nearC,[190,110,90],wk*.18);
    ridge(ctx,hor-H*.04,28*H/800,41,.0034);ctx.fillStyle=rgba(farC,1);ctx.fill();
    ridge(ctx,hor+H*.005,22*H/800,52,.0052);ctx.fillStyle=rgba(nearC,1);ctx.fill();
    /* bruma */
    var mg=ctx.createLinearGradient(0,hor-H*.08,0,hor+H*.04);mg.addColorStop(0,'rgba(255,255,255,0)');mg.addColorStop(.7,rgba(mix([255,255,255],[150,150,220],nk),.20+.12*wk));mg.addColorStop(1,'rgba(255,255,255,0)');
    ctx.fillStyle=mg;ctx.fillRect(0,hor-H*.08,W,H*.12);
    /* pradera */
    var gy=H*.86,gt=mix(hx('#7fd08a'),hx('#1d4a45'),nk),gb=mix(hx('#3e9a5c'),hx('#0d2230'),nk);
    gt=mix(gt,[200,150,90],wk*.18);
    var gg=ctx.createLinearGradient(0,gy-H*.04,0,H);gg.addColorStop(0,rgba(gt,1));gg.addColorStop(1,rgba(gb,1));
    ridge(ctx,gy,10*H/800,63,.006);ctx.fillStyle=gg;ctx.fill();
    /* alfombra de petalos bajo el arbol */
    var tp=treePos();
    ctx.save();ctx.translate(tp.x+tree.bx,H*.935);ctx.scale(1,.16);
    var pg=ctx.createRadialGradient(0,0,0,0,0,tree.rx*1.25);pg.addColorStop(0,'rgba(255,190,210,'+(.55*(1-.4*nk)).toFixed(2)+')');pg.addColorStop(1,'rgba(255,190,210,0)');
    ctx.fillStyle=pg;ctx.beginPath();ctx.arc(0,0,tree.rx*1.25,0,TAU);ctx.fill();ctx.restore();
    /* flores pequeñas */
    var fr=seeded(12);
    for(var fi=0;fi<(mobile?26:60);fi++){
      var fx=fr()*W,fy=H*(.89+fr()*.1);ctx.fillStyle=rgba(fr()<.5?[255,255,255]:[255,225,120],.75*(1-.55*nk));ctx.beginPath();ctx.arc(fx,fy,1.4+fr()*1.3,0,TAU);ctx.fill();
    }
    /* sombra y arbol */
    var sway=Math.sin(T*.55)*.0055,sw2=Math.sin(T*.9+1)*.0015;
    ctx.save();ctx.translate(tp.x+tree.bx,tp.y+tree.by);
    ctx.save();ctx.globalAlpha=.22*day;ctx.fillStyle='#10301c';ctx.beginPath();ctx.ellipse(0,2,tree.rx*.9,tree.h*.03,0,0,TAU);ctx.fill();ctx.restore();
    ctx.rotate(sway+sw2);ctx.translate(-tree.bx,-tree.by);
    var dayA=day*(1-wk*.85),warmA=Math.min(1,wk*1.2)*day+wk*.35*nk,nightA=nk;
    if(nk<1)ctx.drawImage(tree.day,0,0);
    if(wk>.02){ctx.globalAlpha=clamp(wk*1.1,0,1)*(1-nk);ctx.drawImage(tree.warm,0,0);ctx.globalAlpha=1}
    if(nk>.01){ctx.globalAlpha=nk;ctx.drawImage(tree.night,0,0);ctx.globalAlpha=1}
    ctx.restore();
    /* aves (de dia) */
    stepBirds(dt,day>.3&&!reduce,.06,.42);
    var bc=mix([30,34,58],[60,40,60],wk);
    birds.forEach(function(b){drawBird(ctx,b,rgba(bc,.78*day+.0))});
    /* petalos */
    for(var i2=petals.length-1;i2>=0;i2--){
      var pt=petals[i2];
      if(pt.rest>0){pt.rest-=dt;if(pt.rest<=0){petals[i2]=newPetal(false);continue}drawPetal(ctx,pt,clamp(pt.rest/2,0,1)*.75*(1-.5*nk));continue}
      pt.ph+=dt*pt.sf;pt.y+=pt.vy*dt;pt.x+=Math.sin(pt.ph)*pt.sw*dt+8*dt;pt.rot+=pt.vr*dt;
      if(pt.y>=pt.ground){pt.y=pt.ground;pt.rest=rnd(2,5);}
      drawPetal(ctx,pt,.88*(1-.42*nk));
    }
    /* luciernagas */
    var fa=clamp(nk+wk*.35*(h>12?1:0),0,1);
    if(fa>.05)flies.forEach(function(f){
      f.ph+=dt*f.sp;var x=f.x+Math.sin(f.ph*1.3)*26,y=f.y+Math.cos(f.ph)*14;
      var a=(.35+.65*Math.max(0,Math.sin(f.ph*2.1)))*fa;
      glow(ctx,x,y,f.r*6,[255,230,130],.6*a);ctx.fillStyle='rgba(255,248,205,'+a.toFixed(2)+')';ctx.beginPath();ctx.arc(x,y,f.r*.6,0,TAU);ctx.fill();
    });
    /* velo suave para que el texto se lea */
    var vg=ctx.createLinearGradient(0,0,0,H);vg.addColorStop(0,'rgba(0,0,0,.0)');vg.addColorStop(1,'rgba(0,10,30,'+(.10+.10*nk).toFixed(2)+')');
    ctx.fillStyle=vg;ctx.fillRect(0,0,W,H);
  }

  /* ---------- control ---------- */
  function build(){
    if(mode==='night'){buildNight();initNight()}
    else{
      var n=Math.round(W*H/5200);n=clamp(n,100,320);stars=[];
      for(var i=0;i<n;i++)stars.push({x:Math.random()*W,y:Math.random()*H*.8,r:rnd(.4,1.3),ph:rnd(0,TAU),sp:rnd(.6,2.4),col:Math.random()<.7?[255,255,255]:[200,220,255],big:Math.random()<.06});
      buildTree();
    }
  }
  function frame(ts,once){
    if(!once){
      if(!running)return;
      rafId=requestAnimationFrame(frame);
      if(ts-last<32)return;
    }
    var dt=once?0:Math.min(.1,(ts-last)/1000);last=ts;T+=dt;
    if(mode==='night')frameNight(dt);else frameCherry(dt);
  }
  function start(){
    resize();
    window.addEventListener('resize',function(){clearTimeout(start._t);start._t=setTimeout(resize,150)});
    window.addEventListener('mousemove',function(e){mouse.tx=(e.clientX/W-.5)*2;mouse.ty=(e.clientY/H-.5)*2},{passive:true});
    if(mode==='night')window.addEventListener('pointerdown',function(e){if(e.target.closest&&e.target.closest('a,button'))return;spawnShoot(e.clientX,e.clientY,0)},{passive:true});
    document.addEventListener('visibilitychange',function(){
      if(document.hidden){running=false;cancelAnimationFrame(rafId)}else if(!reduce){running=true;last=performance.now();rafId=requestAnimationFrame(frame)}
    });
    if(reduce){frame(0,true);setInterval(function(){frame(0,true)},60000)}
    else{rafId=requestAnimationFrame(frame)}
  }
  start();
}
window.NakanoScene=function(id,mode,opts){var cv=document.getElementById(id);if(cv)return new Scene(cv,mode,opts)};
})();
'''

NG_FONDO_CSS = """<style>
.conbg .panel{background:rgba(8,22,42,.66);backdrop-filter:blur(5px);-webkit-backdrop-filter:blur(5px)}
.conbg .top{background:rgba(8,22,42,.62);backdrop-filter:blur(6px);-webkit-backdrop-filter:blur(6px);padding:10px 16px;border-radius:14px;border:1px solid rgba(204,226,255,.22)}
.conbg .item,.conbg .stat{background:rgba(5,16,32,.62)}
.conbg .ngbar{margin-bottom:10px}
html[data-theme=light] .conbg .panel{background:rgba(255,255,255,.78)}
html[data-theme=light] .conbg .top{background:rgba(255,255,255,.74);color:#172b43;border-color:#b7d3ee}
html[data-theme=light] .conbg .item,html[data-theme=light] .conbg .stat{background:rgba(255,255,255,.7)}
</style>"""

def ng_page(title, body, fondo=False, calm=False):
    token = generate_csrf()
    barra = ng_topbar('plain')
    shell = """<!doctype html><html lang="es"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><meta name="csrf-token" content="__TOKEN__"><title>__TITLE__</title>__BASE____FCSS__<style>html[data-theme=light] body{background:#edf5ff;color:#172b43}html[data-theme=light] .panel,html[data-theme=light] .item,html[data-theme=light] .stat{background:#fff;color:#172b43;border-color:#b7d3ee}html[data-theme=light] input,html[data-theme=light] select,html[data-theme=light] textarea{background:#fff;color:#172b43;border-color:#9cc7ea}html[data-theme=light] button{background:#4aa3df;color:#fff;border-color:#2a6f97}html[data-theme=light] a{color:#1c6aa5}html[data-theme=light] .muted{color:#53708a}html[data-theme=light] label{color:#233f5b}html[data-theme=light] .pill{border-color:#4aa3df}</style></head><body class="__BCLASS__">__FONDO__<main class="wrap __BCLASS__">__BAR____BODY__</main><script>(()=>{const t=document.querySelector("meta[name='csrf-token']").content;document.querySelectorAll("form[method=post],form:not([method])").forEach(f=>{const i=document.createElement("input");i.type="hidden";i.name="csrf_token";i.value=t;f.appendChild(i)});const oldFetch=window.fetch;window.fetch=(url,opts={})=>{opts.headers=Object.assign({},opts.headers||{}, {"X-CSRFToken":t});return oldFetch(url,opts)};})();</script>__SCRIPT__</body></html>"""
    html = render_template_string(shell.replace("__TOKEN__", token).replace("__TITLE__", ng_safe(title)).replace("__BASE__", NG_BASE)
        .replace("__FCSS__", NG_FONDO_CSS if fondo else "").replace("__BCLASS__", "conbg" if fondo else "")
        .replace("__FONDO__", ng_scene_fondo() if fondo else "").replace("__BAR__", barra).replace("__BODY__", body).replace("__SCRIPT__", "__SCENE_SLOT__"))
    if fondo:
        slot = "<script>" + NG_SCENE_JS + "\ntry{NakanoScene('acv','cherry',{calm:" + ("true" if calm else "false") + "})}catch(e){console.log('Fondo:',e)}</script>"
    else:
        slot = ""
    return html.replace("__SCENE_SLOT__", slot)

@app.route('/configuracion', methods=['GET','POST'])
def ng_settings_page():
    if 'user' not in session: return redirect(url_for('login'))
    if request.method=='POST':
        message=request.form.get('message','').strip()
        if not message: return 'Escribe el problema antes de enviarlo.',400
        REPORTES_USUARIOS.append({'usuario':str(session.get('user',{}).get('email','Usuario')),'mensaje':message[:2000],'fecha':time.strftime('%Y-%m-%d %H:%M:%S'),'leido':False})
        return redirect('/configuracion?sent=1')
    sent=request.args.get('sent')=='1'
    admin_link='<a href="/admin">Panel de administración</a>' if session.get('user_id')==ADMIN_EMAIL else ''
    body="""<header class='top'><a href='/selector'>← Selector</a><h2>⚙️ Configuración</h2><span></span></header><section class='panel'><h3>Apariencia</h3><p class='muted'>Elige el modo que prefieras. Se guarda en este navegador.</p><div class='row'><button type='button' onclick=\"document.documentElement.dataset.theme='light';localStorage.setItem('nakanoTheme','light')\">☀️ Modo claro</button><button type='button' onclick=\"document.documentElement.dataset.theme='dark';localStorage.setItem('nakanoTheme','dark')\">🌙 Modo oscuro</button></div>"""+admin_link+"""</section><section class='panel'><h3>Reportar un problema</h3>"""+('<p>Reporte enviado. Gracias por ayudarnos a mejorar.</p>' if sent else '')+"""<form method='post'><textarea name='message' required maxlength='2000' placeholder='Describe el error que encontraste...'></textarea><button>Enviar reporte</button></form></section><style>html[data-theme=light] body{background:#edf5ff;color:#172b43}html[data-theme=light] .panel{background:#fff;color:#172b43}html[data-theme=light] textarea{background:#fff;color:#172b43}</style>"""
    return ng_page('Configuración',body)


@app.route('/perfil')
def ng_profile_page():
    if 'user' not in session: return redirect(url_for('login'))
    u = session.get('user') or {}
    nombre = str(u.get('name') or 'Usuario') if isinstance(u, dict) else str(u)
    correo = str(u.get('email') or '') if isinstance(u, dict) else ''
    foto = str(u.get('picture') or '') if isinstance(u, dict) else ''
    with ng_db() as con:
        r = con.execute("SELECT COUNT(*) n, COALESCE(SUM(score),0) s, COALESCE(SUM(total),0) t FROM ng_exams WHERE uid=? AND state='done'", (ng_uid(),)).fetchone()
    pct = round(100 * r['s'] / r['t']) if r['t'] else 0
    img = (f'<img src="{ng_safe(foto)}" alt="" referrerpolicy="no-referrer" style="width:120px;height:120px;border-radius:50%;object-fit:cover;border:2px solid #aac9e8">'
           if foto.startswith('http') else f'<div style="width:120px;height:120px;border-radius:50%;display:grid;place-items:center;font-size:3rem;border:2px solid #aac9e8">{ng_safe(nombre[:1].upper())}</div>')
    html = (f"<header class='top'><a href='/selector'>← Selector</a><h2>Mi perfil</h2><span></span></header>"
            f"<section class='panel' style='text-align:center'>{img}<h2 style='margin-bottom:4px'>{ng_safe(nombre)}</h2><p class='muted'>{ng_safe(correo)}</p>"
            f"<p class='muted'>Tu nombre y tu foto vienen de tu cuenta de Google.</p></section>"
            f"<section class='panel'><h3>Tu avance en Nakano Academy</h3><div class='stats'><div class='stat'><b>{r['n']}</b>exámenes terminados</div><div class='stat'><b>{pct}%</b>de aciertos</div><div class='stat'><b>{r['s']}</b>respuestas correctas</div></div>"
            f"<p><a class='pill' href='/nakano-academy'>Ir a Nakano Academy</a></p></section>")
    return ng_page('Mi perfil', html)

NG_EXAM_COOLDOWN = {}

NG_LANGS = {
    'Inglés': 'en-US', 'Francés': 'fr-FR', 'Alemán': 'de-DE', 'Italiano': 'it-IT', 'Portugués': 'pt-BR',
    'Japonés': 'ja-JP', 'Chino mandarín': 'zh-CN', 'Coreano': 'ko-KR', 'Ruso': 'ru-RU', 'Latín': '',
}
NG_LANG_KEYS = {
    'Francés': 'é è ê ë à â ç î ï ô ù û œ « »', 'Alemán': 'ä ö ü ß Ä Ö Ü', 'Italiano': 'à è é ì ò ù',
    'Portugués': 'á à â ã ç é ê í ó ô õ ú', 'Inglés': "' \" ? ! , .", 'Latín': 'ā ē ī ō ū æ',
    'Ruso': 'а б в г д е ж з и й к л м н о п р с т у ф х ц ч ш щ ы э ю я',
}
NG_FOCOS = {
    'mixto': 'una mezcla equilibrada de vocabulario, gramática, comprensión de lectura y traducción',
    'vocabulario': 'vocabulario (significado de palabras y frases, sinónimos, uso en contexto)',
    'gramatica': 'gramática (tiempos verbales, artículos, preposiciones, orden de las palabras)',
    'lectura': 'comprensión de lectura (un texto corto en el idioma y una pregunta sobre él)',
    'auditiva': 'comprensión auditiva (el alumno ESCUCHARÁ un texto corto que se lee en voz alta)',
    'traduccion': 'traducción (de español al idioma y del idioma al español)',
}

def ng_init_extra():
    with ng_db() as con:
        con.executescript('''
        CREATE TABLE IF NOT EXISTS ng_cards(id TEXT PRIMARY KEY, uid TEXT NOT NULL, lang TEXT NOT NULL, topic TEXT NOT NULL, level TEXT NOT NULL DEFAULT '', cards TEXT NOT NULL, created REAL NOT NULL);
        ''')
        for col in ("lang TEXT DEFAULT ''", "kind TEXT DEFAULT 'materia'"):
            try: con.execute('ALTER TABLE ng_exams ADD COLUMN ' + col)
            except sqlite3.OperationalError: pass
ng_init_extra()

def ng_ai_json(prompt, max_tokens=3500):
    comp = cliente.chat.completions.create(
        model="openai/gpt-oss-120b", messages=[{"role": "user", "content": prompt}],
        temperature=0.5, max_tokens=max_tokens, reasoning_effort="low")
    txt = comp.choices[0].message.content or ''
    a, b = txt.find('{'), txt.rfind('}')
    return json.loads(txt[a:b+1])

def ng_research(q):
    try:
        res = DDGS().text(q, max_results=4)
        return '\n'.join(f"- {r.get('title','')}: {r.get('body','')[:260]}" for r in res)
    except Exception:
        return ''

def ng_clean_questions(data, nivel, n):
    out = []
    for p in data.get('preguntas', []):
        o = [str(x).strip() for x in p.get('o', [])][:4]
        try: c = int(p.get('c'))
        except Exception: continue
        if len(o) != 4 or not (0 <= c < 4) or not str(p.get('q', '')).strip() or len(set(o)) < 4:
            continue
        idx = list(range(4)); _rnd.shuffle(idx)
        try: d = int(p.get('d', nivel) or nivel)
        except Exception: d = nivel
        out.append({'q': str(p['q']).strip()[:700], 'o': [o[i] for i in idx], 'c': idx.index(c),
                    'e': str(p.get('e', '')).strip()[:450], 'd': max(1, min(5, d)),
                    'a': str(p.get('a', '') or '').strip()[:500]})
    if len(out) < max(3, n // 2):
        raise ValueError('La IA no devolvió suficientes preguntas válidas.')
    return out[:n]

def ng_exam_ai(subject, topic, n, nivel):
    """La IA investiga y crea las preguntas UNA sola vez, al crear el examen."""
    contexto = ng_research(f"{subject} {topic} explicación conceptos clave")
    if nivel in (1, 3, 5):
        dificultad = f"Todas las preguntas deben tener dificultad {nivel} (1 muy fácil, 3 media, 5 muy difícil)."
    else:
        dificultad = f"Dificultad progresiva: empieza en nivel {nivel} (1 fácil a 5 muy difícil) y sube poco a poco hasta el final."
    prompt = f"""Eres profesor. Crea un examen de {n} preguntas de opción múltiple sobre el curso "{subject}", tema "{topic}".
{dificultad}
Cada pregunta tiene 4 opciones (A, B, C, D), solo UNA correcta, las otras 3 plausibles pero claramente incorrectas.
Mezcla tipos: conceptos, aplicación y problemas. Usa símbolos matemáticos con texto simple (x², √, π, ∫) sin LaTeX ni signos $.
Información de apoyo (puede estar vacía):
{contexto}
Responde SOLO un JSON válido, sin texto extra, con este formato:
{{"preguntas":[{{"q":"enunciado","o":["opción A","opción B","opción C","opción D"],"c":0,"e":"explicación corta de por qué es correcta","d":1}}]}}
"c" es el índice (0 a 3) de la opción correcta."""
    return ng_clean_questions(ng_ai_json(prompt), nivel, n)

def ng_lang_ai(idioma, nivel, foco, tema, n):
    foco_txt = NG_FOCOS.get(foco, NG_FOCOS['mixto'])
    extra_audio = ''
    if foco == 'auditiva':
        extra_audio = ('En CADA pregunta incluye el campo "a" con el texto en ' + idioma + ' que se leerá en voz alta (1 a 3 frases). '
                       'El enunciado "q" va en español, NO repite el texto y pregunta algo sobre lo que se escuchó.')
    elif foco in ('mixto', 'vocabulario'):
        extra_audio = 'Cuando la pregunta trate de una palabra o frase en ' + idioma + ', pon esa palabra o frase en el campo "a" para que se pueda escuchar su pronunciación; si no aplica, deja "a" vacío.'
    else:
        extra_audio = 'Si la pregunta usa un texto en ' + idioma + ', ponlo también en el campo "a"; si no, deja "a" vacío.'
    contexto = ng_research(f"aprender {idioma} nivel {nivel} {tema}") if tema else ''
    prompt = f"""Eres profesor de {idioma}. Crea un examen de {n} preguntas de opción múltiple para un estudiante hispanohablante de nivel {nivel} (escala MCER A1–C2).
Enfoque: {foco_txt}.
{('Tema o situación: ' + tema + '.') if tema else ''}
Dificultad progresiva dentro del nivel {nivel}: empieza algo más fácil y termina más difícil.
Las instrucciones y explicaciones van en español; el contenido que se evalúa va en {idioma} (si el idioma usa otro alfabeto, agrega la pronunciación entre paréntesis).
Cada pregunta tiene 4 opciones, solo UNA correcta, las otras 3 plausibles. La explicación "e" dice por qué es correcta y da la regla o la traducción.
{extra_audio}
Información de apoyo (puede estar vacía):
{contexto}
Responde SOLO un JSON válido con este formato:
{{"preguntas":[{{"q":"enunciado","a":"texto en {idioma} o vacío","o":["A","B","C","D"],"c":0,"e":"explicación","d":1}}]}}
"c" es el índice (0 a 3) de la opción correcta."""
    return ng_clean_questions(ng_ai_json(prompt), 2, n)

def ng_cards_ai(idioma, nivel, tema, n=12):
    prompt = f"""Eres profesor de {idioma}. Crea {n} tarjetas de vocabulario para un estudiante hispanohablante de nivel {nivel} (MCER){(' sobre el tema: ' + tema) if tema else ''}.
Cada tarjeta: la palabra o frase en {idioma} ("p"), su traducción al español ("t"), una pronunciación aproximada para hispanohablantes ("pr", vacía si no hace falta), una frase de ejemplo corta en {idioma} ("ej") y su traducción ("ejt").
Palabras útiles y distintas entre sí. Responde SOLO un JSON válido:
{{"tarjetas":[{{"p":"...","t":"...","pr":"...","ej":"...","ejt":"..."}}]}}"""
    data = ng_ai_json(prompt, 3000)
    out = []
    for c in data.get('tarjetas', []):
        p, t = str(c.get('p', '')).strip(), str(c.get('t', '')).strip()
        if p and t:
            out.append({'p': p[:80], 't': t[:120], 'pr': str(c.get('pr', '') or '').strip()[:80],
                        'ej': str(c.get('ej', '') or '').strip()[:220], 'ejt': str(c.get('ejt', '') or '').strip()[:220]})
    if len(out) < 5:
        raise ValueError('La IA no devolvió suficientes tarjetas.')
    return out[:n]

NG_KEYS = {
 'Básico': [('+','suma','2 + 3'),('−','resta','5 − 2'),('×','multiplicación','4 × 3'),('÷','división','8 ÷ 2'),('=','igual','x = 5'),('≠','distinto','a ≠ b'),('≈','aproximado','π ≈ 3,14'),('±','más o menos','x = ±2'),('%','porcentaje','20% de 50'),('/','fracción','(1 − 3,3)/(9 − 2)')],
 'Corchetes y comillas': [('( )','paréntesis','(a + b)'),('[ ]','corchetes','[2 + (3 × 4)]'),('{ }','llaves','{1, 2, 3}'),('" "','comillas','"dato"'),("' '",'comillas simples',"'x'"),('« »','comillas latinas','«cita»')],
 'Potencias y raíces': [('²','al cuadrado','x²'),('³','al cubo','x³'),('^','potencia','2^5'),('√','raíz cuadrada','√9 = 3'),('∛','raíz cúbica','∛27 = 3'),('ⁿ√','raíz n','ⁿ√x'),('|x|','valor absoluto','|−4| = 4'),('₁','subíndice','x₁')],
 'Álgebra': [('x','variable','2x + 1'),('y','variable','y = 2x'),('π','pi','2πr'),('∞','infinito','x → ∞'),('≤','menor o igual','x ≤ 3'),('≥','mayor o igual','x ≥ 1'),('<','menor que','2 < 3'),('>','mayor que','5 > 1')],
 'Cálculo': [('∫','integral','∫ x dx = x²/2'),('∑','suma de términos','∑ i = 1 + 2 + 3'),('∏','producto','∏ i'),('lim','límite','lim x→0'),('→','tiende a','x → 2'),('d/dx','derivada','d/dx x² = 2x'),('∂','derivada parcial','∂f/∂x'),('Δ','cambio','Δx')],
 'Trigonometría': [('sen','seno','sen 30° = 0,5'),('cos','coseno','cos 60° = 0,5'),('tan','tangente','tan 45° = 1'),('θ','ángulo','sen θ'),('°','grados','90°'),('rad','radianes','π rad = 180°')],
 'Geometría': [('△','triángulo','△ABC'),('∠','ángulo','∠ABC = 90°'),('⊥','perpendicular','AB ⊥ CD'),('∥','paralelas','AB ∥ CD'),('≅','congruente','△ABC ≅ △DEF'),('∼','semejante','△ABC ∼ △DEF'),('⌒','arco','⌒AB')],
 'Estadística': [('x̄','media','x̄ = 4,5'),('σ','desviación estándar','σ = 1,2'),('μ','media poblacional','μ = 10'),('P( )','probabilidad','P(A) = 0,5'),('n!','factorial','5! = 120'),('C(n,k)','combinaciones','C(5,2) = 10')],
 'Conjuntos y lógica': [('∈','pertenece','2 ∈ A'),('∉','no pertenece','5 ∉ A'),('⊂','subconjunto','A ⊂ B'),('∪','unión','A ∪ B'),('∩','intersección','A ∩ B'),('∅','vacío','A ∩ B = ∅'),('∀','para todo','∀x'),('∃','existe','∃x'),('∧','y','p ∧ q'),('∨','o','p ∨ q'),('¬','no','¬p'),('⇒','implica','p ⇒ q'),('⇔','equivale','p ⇔ q')],
 'Física': [('v','velocidad','v = d/t'),('a','aceleración','a = Δv/t'),('F','fuerza','F = m·a'),('·','multiplicar','m · a'),('ω','velocidad angular','ω = 2π/T'),('Ω','ohmio','10 Ω'),('λ','longitud de onda','λ = v/f'),('m/s','metros por segundo','20 m/s')],
 'Química': [('→','reacción','H₂ + O₂ → H₂O'),('⇌','equilibrio','N₂ + 3H₂ ⇌ 2NH₃'),('₂','subíndice 2','H₂O'),('₃','subíndice 3','NH₃'),('⁺','carga positiva','Na⁺'),('⁻','carga negativa','Cl⁻'),('↑','gas','CO₂ ↑'),('↓','precipitado','AgCl ↓'),('mol','mol','2 mol')],
 'Griego': [(c,'letra griega',c) for c in 'αβγδεζηθλμνξπρσφψω'],
}

def ng_lang_keys(idioma):
    chars = NG_LANG_KEYS.get(idioma, '')
    if not chars: return None
    return {'Caracteres': [[c, 'carácter', c] for c in chars.split()]}

def ng_scene_fondo():
    return '<canvas id="acv" aria-hidden="true" style="position:fixed;inset:0;z-index:-1"></canvas>'

@app.route('/nakano-academy')
def ng_academy():
    if 'user' not in session: return redirect(url_for('login'))
    uid = ng_uid()
    with ng_db() as con:
        ex = con.execute("SELECT * FROM ng_exams WHERE uid=? ORDER BY created DESC LIMIT 60", (uid,)).fetchall()
        mat = con.execute("SELECT subject, COUNT(*) n, SUM(score) s, SUM(total) t FROM ng_exams WHERE uid=? AND state='done' GROUP BY lower(subject) ORDER BY MAX(finished) DESC LIMIT 8", (uid,)).fetchall()
        cards = con.execute("SELECT id,lang,topic,level,created FROM ng_cards WHERE uid=? ORDER BY created DESC LIMIT 15", (uid,)).fetchall()
    hechos = [e for e in ex if e['state'] == 'done']
    tot_s = sum(e['score'] for e in hechos); tot_t = sum(e['total'] for e in hechos)
    pct = round(100 * tot_s / tot_t) if tot_t else 0
    mejor = max([round(100 * e['score'] / e['total']) for e in hechos if e['total']] or [0])
    stats = f"<div class='stats'><div class='stat'><b>{len(hechos)}</b>exámenes terminados</div><div class='stat'><b>{pct}%</b>promedio de aciertos</div><div class='stat'><b>{mejor}%</b>mejor nota</div></div>"
    if mat:
        stats += "<h3 style='margin-top:16px'>Por curso o idioma</h3>" + ''.join(
            f"<p style='margin:8px 0 2px'>{ng_safe(m['subject'])} · {m['n']} examen(es) · {round(100*m['s']/m['t']) if m['t'] else 0}%</p><div class='bar'><i style='width:{round(100*m['s']/m['t']) if m['t'] else 0}%'></i></div>" for m in mat)
    abiertos = [e for e in ex if e['state'] != 'done']
    pend = ''
    if abiertos:
        pend = "<section class='panel'><h2>▶️ Continúa donde te quedaste</h2>" + ''.join(
            f"<article class='item'><h3>{'🌍' if e['kind']=='idioma' else '📚'} {ng_safe(e['subject'])} · {ng_safe(e['topic'])}</h3><a class='pill' href='/academy/examen/{e['id']}'>Continuar</a> "
            f"<form method='post' action='/academy/examen/{e['id']}/borrar' style='display:inline'><button type='submit' class='ghost'>🗑️</button></form></article>" for e in abiertos[:3]) + "</section>"
    filas = ''
    for e in hechos:
        fecha = time.strftime('%d/%m %H:%M', time.localtime(e['created']))
        p = round(100 * e['score'] / e['total']) if e['total'] else 0
        tipo = 'idioma' if e['kind'] == 'idioma' else 'materia'
        filas += (f"<article class='item' data-k='{tipo}'><h3>{'🌍' if tipo=='idioma' else '📚'} {ng_safe(e['subject'])} · {ng_safe(e['topic'])}</h3>"
                  f"<p class='muted'>{fecha} · {e['score']}/{e['total']} correctas ({p}%)</p>"
                  f"<a class='pill' href='/academy/examen/{e['id']}/resultado'>Ver resultado</a> "
                  f"<form method='post' action='/academy/examen/{e['id']}/repasar' style='display:inline'><button type='submit'>🔁 Repasar mis errores</button></form> "
                  f"<form method='post' action='/academy/examen/{e['id']}/borrar' style='display:inline' onsubmit=\"return confirm('¿Borrar este examen del historial?')\"><button type='submit' class='ghost'>🗑️</button></form></article>")
    filas = filas or "<p class='muted'>Todavía no has terminado exámenes.</p>"
    tarj = ''.join(
        f"<article class='item'><h3>🃏 {ng_safe(c['lang'])} · {ng_safe(c['topic'] or 'Vocabulario')} <span class='muted'>({ng_safe(c['level'])})</span></h3>"
        f"<a class='pill' href='/academy/tarjetas/{c['id']}'>Estudiar</a> "
        f"<form method='post' action='/academy/tarjetas/{c['id']}/borrar' style='display:inline'><button type='submit' class='ghost'>🗑️</button></form></article>" for c in cards)
    tarj = f"<section class='panel'><h2>🃏 Tus tarjetas de vocabulario</h2>{tarj}</section>" if tarj else ''
    idiomas = ''.join(f"<option>{ng_safe(k)}</option>" for k in NG_LANGS)
    niveles = ''.join(f"<option value='{v}'>{t}</option>" for v, t in (('A1', 'A1 · Principiante'), ('A2', 'A2 · Básico'), ('B1', 'B1 · Intermedio'), ('B2', 'B2 · Intermedio alto'), ('C1', 'C1 · Avanzado')))
    css_tabs = '''<style>.tabs{display:flex;gap:8px;flex-wrap:wrap;margin-bottom:12px}.tabs button.on{background:#2a7a4b;color:#fff;border-color:#8fe0ae}button.ghost{background:transparent;padding:6px 10px}button.alt{background:#5b3f8a;border-color:#b79be0;color:#fff}</style>'''
    html = f'''<header class="top"><a href="/selector">← Selector</a><h2>NAKANO ACADEMY</h2><span></span></header>
{pend}
<section class="panel"><h2>Refuerza tus conocimientos</h2>
<div class="tabs"><button type="button" id="tabM" class="on">📚 Materias</button><button type="button" id="tabI">🌍 Idiomas</button></div>
<form method="post" action="/academy/examen/crear" id="fM" onsubmit="ngGo(this)">
<input type="hidden" name="tipo" value="materia">
<p class="muted">Elige un curso y un tema. La IA investiga y crea un examen de opción múltiple (A–D). Al terminar ves tu nota, la respuesta correcta y la explicación de cada pregunta.</p>
<div class="row"><label>Curso o materia<input name="subject" required maxlength="70" placeholder="Ej: Matemática"></label>
<label>Tema específico<input name="topic" required maxlength="100" placeholder="Ej: Ecuaciones de segundo grado"></label></div>
<div class="row"><label>Preguntas<input type="number" name="n" min="5" max="20" value="10"></label>
<label>Dificultad<select name="nivel"><option value="auto">Progresiva (sube sola)</option><option value="1">Fácil</option><option value="3">Media</option><option value="5">Difícil</option></select></label>
<label>Segundos por pregunta<input type="number" name="secs" min="15" max="600" value="60"></label></div>
<label><input type="checkbox" name="sintiempo" value="1">Sin límite de tiempo (practicar con calma)</label>
<button type="submit">Crear examen</button></form>
<form method="post" action="/academy/examen/crear" id="fI" onsubmit="ngGo(this)" style="display:none">
<input type="hidden" name="tipo" value="idioma">
<p class="muted">Practica un idioma con exámenes A–D. Puedes <b>escuchar</b> la pronunciación con el botón 🔊 (usa la voz de tu dispositivo).</p>
<div class="row"><label>Idioma<select name="idioma">{idiomas}</select></label>
<label>Tu nivel<select name="nivel_i">{niveles}</select></label>
<label>Enfoque<select name="foco"><option value="mixto">Mixto</option><option value="vocabulario">Vocabulario</option><option value="gramatica">Gramática</option><option value="lectura">Comprensión de lectura</option><option value="auditiva">Comprensión auditiva 🔊</option><option value="traduccion">Traducción</option></select></label></div>
<label>Tema o situación (opcional)<input name="topic" maxlength="100" placeholder="Ej: viajes, restaurante, trabajo, presentarse"></label>
<div class="row"><label>Preguntas<input type="number" name="n" min="5" max="20" value="10"></label>
<label>Segundos por pregunta<input type="number" name="secs" min="15" max="600" value="60"></label></div>
<label><input type="checkbox" name="sintiempo" value="1">Sin límite de tiempo</label>
<div class="row"><button type="submit">Crear examen de idioma</button>
<button type="submit" formaction="/academy/tarjetas/crear" class="alt">🃏 Crear tarjetas de vocabulario</button></div></form>
</section>
<section class="panel"><h2>Tu avance</h2>{stats}</section>
{tarj}
<section class="panel"><h2>Historial</h2>
<div class="tabs"><button type="button" class="on" data-f="all">Todo</button><button type="button" data-f="materia">📚 Materias</button><button type="button" data-f="idioma">🌍 Idiomas</button></div>
<div id="hist">{filas}</div></section>
{css_tabs}
<script>
function ngGo(f){{setTimeout(function(){{f.querySelectorAll('button[type=submit]').forEach(function(b){{b.disabled=true}});var b=f.querySelector('button[type=submit]');b.textContent='La IA está investigando y preparando todo…'}},30)}}
(function(){{
var M=document.getElementById('fM'),I=document.getElementById('fI'),tm=document.getElementById('tabM'),ti=document.getElementById('tabI');
tm.onclick=function(){{M.style.display='';I.style.display='none';tm.classList.add('on');ti.classList.remove('on')}};
ti.onclick=function(){{I.style.display='';M.style.display='none';ti.classList.add('on');tm.classList.remove('on')}};
document.querySelectorAll('[data-f]').forEach(function(b){{b.onclick=function(){{document.querySelectorAll('[data-f]').forEach(function(x){{x.classList.remove('on')}});b.classList.add('on');var f=b.dataset.f;document.querySelectorAll('#hist .item').forEach(function(it){{it.style.display=(f==='all'||it.dataset.k===f)?'':'none'}})}}}});
}})();
</script>'''
    return ng_page('Nakano Academy', html, fondo=True)

def ng_exam_new(uid, subject, topic, secs, qs, lang='', kind='materia'):
    eid = uuid4().hex[:12]
    with ng_db() as con:
        con.execute("INSERT INTO ng_exams(id,uid,subject,topic,days,secs,qs,total,created,lang,kind) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                    (eid, uid, subject, topic, 1, secs, json.dumps(qs, ensure_ascii=False), len(qs), time.time(), lang, kind))
    return eid

def ng_espera(uid):
    if time.time() - NG_EXAM_COOLDOWN.get(uid, 0) < 20:
        return ng_page('Espera', "<section class='panel'><h2>Espera unos segundos</h2><p>Puedes crear otro en 20 segundos.</p><a href='/nakano-academy'>← Volver</a></section>", fondo=True), 429
    return None

def ng_form_num(k, d, lo, hi):
    try: return max(lo, min(hi, int(request.form.get(k, d))))
    except Exception: return d

ERR_IA = "<section class='panel'><h2>No pude crearlo</h2><p>La IA no respondió bien. Intenta de nuevo en un momento.</p><a href='/nakano-academy'>← Volver</a></section>"

@app.route('/academy/examen/crear', methods=['POST'])
def ng_exam_create():
    if 'user' not in session: return redirect(url_for('login'))
    uid = ng_uid()
    w = ng_espera(uid)
    if w: return w
    n, secs = ng_form_num('n', 10, 5, 20), ng_form_num('secs', 60, 15, 600)
    if request.form.get('sintiempo'): secs = 0
    tipo = request.form.get('tipo', 'materia')
    try:
        if tipo == 'idioma':
            idioma = request.form.get('idioma', '')
            if idioma not in NG_LANGS: return redirect('/nakano-academy')
            nivel = request.form.get('nivel_i', 'A1')
            if nivel not in ('A1', 'A2', 'B1', 'B2', 'C1'): nivel = 'A1'
            foco = request.form.get('foco', 'mixto')
            if foco not in NG_FOCOS: foco = 'mixto'
            tema = request.form.get('topic', '').strip()[:100]
            NG_EXAM_COOLDOWN[uid] = time.time()
            qs = ng_lang_ai(idioma, nivel, foco, tema, n)
            etiqueta = {'mixto': 'Mixto', 'vocabulario': 'Vocabulario', 'gramatica': 'Gramática', 'lectura': 'Lectura', 'auditiva': 'Auditiva', 'traduccion': 'Traducción'}[foco]
            eid = ng_exam_new(uid, idioma, f"{nivel} · {etiqueta}" + (f" · {tema}" if tema else ''), secs, qs, NG_LANGS[idioma], 'idioma')
            return redirect('/academy/examen/' + eid)
        subject = request.form.get('subject', '').strip()[:70]
        topic = request.form.get('topic', '').strip()[:100]
        if not subject or not topic: return redirect('/nakano-academy')
        with ng_db() as con:
            hechos = con.execute("SELECT COUNT(*) n FROM ng_exams WHERE uid=? AND state='done' AND lower(subject)=lower(?)", (uid, subject)).fetchone()['n']
        sel = request.form.get('nivel', 'auto')
        nivel = int(sel) if sel in ('1', '3', '5') else max(1, min(3, 1 + hechos // 2))
        NG_EXAM_COOLDOWN[uid] = time.time()
        qs = ng_exam_ai(subject, topic, n, nivel)
        return redirect('/academy/examen/' + ng_exam_new(uid, subject, topic, secs, qs))
    except Exception as e:
        print('Error generando examen:', repr(e), flush=True)
        return ng_page('Error', ERR_IA, fondo=True), 502

@app.route('/academy/tarjetas/crear', methods=['POST'])
def ng_cards_create():
    if 'user' not in session: return redirect(url_for('login'))
    uid = ng_uid()
    w = ng_espera(uid)
    if w: return w
    idioma = request.form.get('idioma', '')
    if idioma not in NG_LANGS: return redirect('/nakano-academy')
    nivel = request.form.get('nivel_i', 'A1')
    if nivel not in ('A1', 'A2', 'B1', 'B2', 'C1'): nivel = 'A1'
    tema = request.form.get('topic', '').strip()[:100]
    NG_EXAM_COOLDOWN[uid] = time.time()
    try:
        cards = ng_cards_ai(idioma, nivel, tema)
    except Exception as e:
        print('Error generando tarjetas:', repr(e), flush=True)
        return ng_page('Error', ERR_IA, fondo=True), 502
    cid = uuid4().hex[:12]
    with ng_db() as con:
        con.execute("INSERT INTO ng_cards(id,uid,lang,topic,level,cards,created) VALUES(?,?,?,?,?,?,?)",
                    (cid, uid, idioma, tema, nivel, json.dumps(cards, ensure_ascii=False), time.time()))
    return redirect('/academy/tarjetas/' + cid)

@app.route('/academy/tarjetas/<cid>')
def ng_cards_page(cid):
    if 'user' not in session: return redirect(url_for('login'))
    with ng_db() as con:
        c = con.execute("SELECT * FROM ng_cards WHERE id=? AND uid=?", (cid, ng_uid())).fetchone()
    if not c: return 'No encontrado', 404
    data = json.dumps(json.loads(c['cards']), ensure_ascii=False).replace('{{', '{ {').replace('{%', '{ %').replace('</', '<\\/')
    body = '''<header class="top"><a href="/nakano-academy">← Academy</a><h2>__TIT__</h2><span class="pill" id="cProg">--</span></header>
<section class="panel" style="text-align:center">
<div id="card" class="flash" tabindex="0" role="button" aria-label="Voltear tarjeta"><div id="front"></div><div id="back" style="display:none"></div></div>
<p class="muted" id="hint">Toca la tarjeta (o pulsa Espacio) para ver la traducción</p>
<div class="row" style="justify-content:center"><button id="say">🔊 Escuchar</button><button id="slow">🐢 Lento</button></div>
<div class="row" style="justify-content:center;margin-top:12px"><button id="no" style="background:#7a2a2a;color:#fff">❌ Aún no la sé</button><button id="si" style="background:#2a7a4b;color:#fff">✅ La sé</button></div>
</section>
<style>.flash{min-height:210px;display:grid;place-items:center;border:2px solid #6b93bf;border-radius:18px;padding:22px;margin:0 auto 12px;max-width:560px;cursor:pointer;background:#0a1c33;font-size:1.3rem;transition:transform .2s}.flash:hover{transform:translateY(-2px)}.flash h1{margin:0 0 8px;font-size:2.2rem}html[data-theme=light] .flash{background:#fff;color:#172b43;border-color:#9cc7ea}</style>
<script>
(function(){
var C=__DATA__,LANG="__LANG__",KEY="ngc___CID__",deck=C.map(function(_,i){return i}),pos=0,flip=false,known=0,slow=false;
var f=document.getElementById('front'),b=document.getElementById('back'),pr=document.getElementById('cProg');
function esc(s){return String(s).replace(/[&<>"']/g,function(c){return({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'})[c]})}
function say(t){try{if(!t||!window.speechSynthesis)return;speechSynthesis.cancel();var u=new SpeechSynthesisUtterance(t);if(LANG)u.lang=LANG;u.rate=slow?.6:.95;speechSynthesis.speak(u)}catch(e){}}
function show(){
  if(pos>=deck.length){
    document.getElementById('card').innerHTML='<div><h1>🎉 ¡Terminaste!</h1><p>Supiste '+known+' de '+C.length+' tarjetas.</p></div>';
    document.querySelector('.panel .row').style.display='none';document.querySelectorAll('.panel .row')[1].innerHTML='<button id="rep">🔁 Repetir las que no sabía</button><a class="pill" href="/nakano-academy">Volver</a>';
    document.getElementById('hint').textContent='';
    var r=document.getElementById('rep');if(r)r.onclick=function(){location.reload()};return}
  var c=C[deck[pos]];flip=false;
  f.style.display='';b.style.display='none';
  f.innerHTML='<h1>'+esc(c.p)+'</h1>'+(c.pr?'<div class="muted">'+esc(c.pr)+'</div>':'');
  b.innerHTML='<h1>'+esc(c.t)+'</h1>'+(c.ej?'<p>'+esc(c.ej)+'</p><p class="muted">'+esc(c.ejt)+'</p>':'');
  pr.textContent=(pos+1)+' / '+deck.length;say(c.p);
}
function turn(){if(pos>=deck.length)return;flip=!flip;f.style.display=flip?'none':'';b.style.display=flip?'':'none';document.getElementById('hint').textContent=flip?'¿La sabías?':'Toca la tarjeta para ver la traducción'}
document.getElementById('card').onclick=turn;
document.addEventListener('keydown',function(e){if(e.code==='Space'){e.preventDefault();turn()}else if(e.key==='ArrowRight')mark(true);else if(e.key==='ArrowLeft')mark(false)});
function mark(ok){if(pos>=deck.length)return;if(ok)known++;else deck.push(deck[pos]);pos++;show()}
document.getElementById('si').onclick=function(){mark(true)};document.getElementById('no').onclick=function(){mark(false)};
document.getElementById('say').onclick=function(){if(pos<deck.length){var c=C[deck[pos]];say(flip&&c.ej?c.ej:c.p)}};
document.getElementById('slow').onclick=function(){slow=!slow;this.style.background=slow?'#2a7a4b':''};
show();
})();
</script>'''
    body = (body.replace('__TIT__', ng_safe('🃏 ' + c['lang'] + ' · ' + (c['topic'] or 'Vocabulario')))
            .replace('__DATA__', data).replace('__LANG__', NG_LANGS.get(c['lang'], '')).replace('__CID__', cid))
    return ng_page('Tarjetas', body, fondo=True)

@app.route('/academy/tarjetas/<cid>/borrar', methods=['POST'])
def ng_cards_delete(cid):
    if 'user' not in session: return redirect(url_for('login'))
    with ng_db() as con: con.execute("DELETE FROM ng_cards WHERE id=? AND uid=?", (cid, ng_uid()))
    return redirect('/nakano-academy')

def ng_exam_get(eid):
    with ng_db() as con:
        return con.execute("SELECT * FROM ng_exams WHERE id=? AND uid=?", (eid, ng_uid())).fetchone()

@app.route('/academy/examen/<eid>/borrar', methods=['POST'])
def ng_exam_delete(eid):
    if 'user' not in session: return redirect(url_for('login'))
    with ng_db() as con: con.execute("DELETE FROM ng_exams WHERE id=? AND uid=?", (eid, ng_uid()))
    return redirect('/nakano-academy')

@app.route('/academy/examen/<eid>/repasar', methods=['POST'])
def ng_exam_review(eid):
    if 'user' not in session: return redirect(url_for('login'))
    e = ng_exam_get(eid)
    if not e or e['state'] != 'done': return redirect('/nakano-academy')
    qs = []
    for d in json.loads(e['detail'] or '[]'):
        if d.get('ok'): continue
        idx = list(range(4)); _rnd.shuffle(idx)
        qs.append({'q': d['q'], 'o': [d['o'][i] for i in idx], 'c': idx.index(d['c']), 'e': d.get('e', ''), 'd': 1, 'a': d.get('a', '')})
    if not qs:
        return ng_page('Repaso', "<section class='panel'><h2>¡Sin errores!</h2><p>Respondiste todo bien, no hay nada que repasar.</p><a href='/nakano-academy'>← Volver</a></section>", fondo=True)
    return redirect('/academy/examen/' + ng_exam_new(ng_uid(), e['subject'], 'Repaso: ' + e['topic'], e['secs'], qs, e['lang'] or '', e['kind'] or 'materia'))

@app.route('/api/academy/examen/<eid>')
def ng_exam_api(eid):
    if 'user' not in session: return jsonify({'error': 'Sesión requerida'}), 401
    e = ng_exam_get(eid)
    if not e: return jsonify({'error': 'No encontrado'}), 404
    if e['state'] == 'done': return jsonify({'error': 'Examen ya terminado'}), 409
    qs = json.loads(e['qs'])
    return jsonify({'subject': e['subject'], 'topic': e['topic'], 'secs': e['secs'], 'lang': e['lang'] or '', 'kind': e['kind'] or 'materia',
                    'preguntas': [{'q': q['q'], 'o': q['o'], 'd': q['d'], 'a': q.get('a', '')} for q in qs]})

@app.route('/api/academy/examen/<eid>/terminar', methods=['POST'])
def ng_exam_finish(eid):
    if 'user' not in session: return jsonify({'error': 'Sesión requerida'}), 401
    uid = ng_uid()
    resp = (request.get_json(silent=True) or {}).get('respuestas', [])
    if not isinstance(resp, list): resp = []
    with ng_db() as con:
        con.execute('BEGIN IMMEDIATE')
        e = con.execute("SELECT * FROM ng_exams WHERE id=? AND uid=?", (eid, uid)).fetchone()
        if not e: return jsonify({'error': 'No encontrado'}), 404
        if e['state'] == 'done': return jsonify({'ok': True, 'ya': True})
        qs = json.loads(e['qs'])
        det, score = [], 0
        for i, q in enumerate(qs):
            r = resp[i] if i < len(resp) and isinstance(resp[i], dict) else {}
            ch = r.get('op')
            ch = ch if isinstance(ch, int) and not isinstance(ch, bool) and 0 <= ch < 4 else None
            ok = (ch == q['c']); score += 1 if ok else 0
            pasos = [str(x)[:300] for x in r['pasos']][:12] if isinstance(r.get('pasos'), list) else []
            det.append({'q': q['q'], 'o': q['o'], 'c': q['c'], 'e': q['e'], 'a': q.get('a', ''), 'op': ch, 'ok': ok, 'pasos': pasos})
        con.execute("UPDATE ng_exams SET state='done',score=?,finished=?,detail=? WHERE id=?",
                    (score, time.time(), json.dumps(det, ensure_ascii=False), eid))
    return jsonify({'ok': True})

@app.route('/academy/examen/<eid>/resultado')
def ng_exam_result(eid):
    if 'user' not in session: return redirect(url_for('login'))
    e = ng_exam_get(eid)
    if not e: return 'Examen no encontrado', 404
    if e['state'] != 'done': return redirect('/academy/examen/' + eid)
    det = json.loads(e['detail'] or '[]')
    L = 'ABCD'; filas = ''
    for i, d in enumerate(det, 1):
        tu = L[d['op']] + ') ' + ng_safe(d['o'][d['op']]) if d['op'] is not None else 'Sin responder'
        pasos = ''.join(f'<li>{ng_safe(p)}</li>' for p in d['pasos'] if p.strip())
        oir = f"<button type='button' class='say' data-t='{ng_safe(d['a'])}'>🔊</button>" if (e['lang'] and d.get('a')) else ''
        texto = f"<p class='muted'>🗣️ {ng_safe(d['a'])} {oir}</p>" if d.get('a') else ''
        filas += (f"<article class='item'><h3>{'✅' if d['ok'] else '❌'} {i}. {ng_safe(d['q'])}</h3>{texto}"
                  f"<p>Tu respuesta: {tu}</p>" + ('' if d['ok'] else f"<p>Correcta: <b>{L[d['c']]}) {ng_safe(d['o'][d['c']])}</b></p>") +
                  f"<p class='muted'>{ng_safe(d['e'])}</p>" + (f"<details><summary>Tus pasos</summary><ol>{pasos}</ol></details>" if pasos else '') + "</article>")
    p = round(100 * e['score'] / e['total']) if e['total'] else 0
    msg = '¡Excelente trabajo! 🌟' if p >= 85 else 'Muy bien, sigue así 💪' if p >= 60 else 'Vas avanzando. Repasa tus errores y vuelve a intentarlo 📘'
    script = ("<script>(function(){var L=" + json.dumps(e['lang'] or '') + ";document.querySelectorAll('.say').forEach(function(b){b.onclick=function(){try{speechSynthesis.cancel();var u=new SpeechSynthesisUtterance(b.dataset.t);if(L)u.lang=L;u.rate=.9;speechSynthesis.speak(u)}catch(e){}}})})();</script>")
    html = (f"<header class='top'><a href='/nakano-academy'>← Academy</a><h2>Resultado</h2><span></span></header>"
            f"<section class='panel' style='text-align:center'><h2>{ng_safe(e['subject'])} · {ng_safe(e['topic'])}</h2><h1 style='font-size:3rem;margin:6px 0'>{e['score']} / {e['total']}</h1><p>{p}% de aciertos · {msg}</p>"
            f"<p>✅ Correctas: {e['score']} · ❌ Incorrectas: {e['total'] - e['score']}</p>"
            f"<form method='post' action='/academy/examen/{eid}/repasar' style='display:inline'><button type='submit'>🔁 Repasar mis errores</button></form> <a class='pill' href='/nakano-academy'>Nuevo examen</a></section>"
            f"<section class='panel'>{filas}</section>" + script)
    return ng_page('Resultado', html, fondo=True)

@app.route('/academy/examen/<eid>')
def ng_exam_page(eid):
    if 'user' not in session: return redirect(url_for('login'))
    e = ng_exam_get(eid)
    if not e: return 'Examen no encontrado', 404
    if e['state'] == 'done': return redirect('/academy/examen/' + eid + '/resultado')
    es_idioma = (e['kind'] == 'idioma')
    claves = ng_lang_keys(e['subject']) if es_idioma else NG_KEYS
    teclas = json.dumps(claves or {}, ensure_ascii=False).replace('{{', '{ {').replace('{%', '{ %').replace('</', '<\\/')
    body = '''<header class="top"><a href="/nakano-academy" onclick="return confirm('Tu avance se guarda. Puedes continuar luego desde Academy. ¿Salir?')">← Salir</a><h2 id="xTit">Examen</h2><span class="pill" id="xTime">--</span></header>
<div class="bar" style="margin-bottom:10px"><i id="xProg" style="width:0"></i></div>
<div id="dots" class="dots"></div>
<section class="panel" id="xBox"><p>Cargando examen…</p></section>
<style>.opt{display:block;width:100%;text-align:left;margin:6px 0;padding:12px}.opt.sel{background:#2a7a4b;border-color:#8fe0ae;color:#fff}.kbd button{margin:2px;padding:6px 10px;min-width:38px}.ktabs button{margin:2px;padding:5px 9px;font-size:13px}.ktabs button.on{background:#2a7a4b;color:#fff}#tip{position:fixed;z-index:100000;background:#000d;color:#fff;border:1px solid #8dbce9;border-radius:8px;padding:6px 10px;font-size:13px;pointer-events:none;display:none;max-width:240px}.step{display:flex;gap:6px;margin:5px 0;align-items:center}.step input{flex:1;margin:0}.dots{display:flex;flex-wrap:wrap;gap:5px;margin-bottom:12px}.dots span{width:26px;height:26px;border-radius:50%;display:grid;place-items:center;font-size:12px;border:1px solid #6b93bf;background:#0a1c33;color:#cfe0f5}.dots span.ok{background:#2a7a4b;color:#fff;border-color:#8fe0ae}.dots span.cur{outline:2px solid #ffd76b}.dots span.flag{border-color:#ffd76b}html[data-theme=light] .dots span{background:#fff;color:#172b43}</style>
<div id="tip"></div>
<script>
(()=>{
const EID="__EID__", KEYS=__KEYS__, SKEY="ngx_"+EID;
let P=[],i=0,t0=0,timer=null,resp=[],secs=60,focus=null,LANG="",KIND="materia",tab=Object.keys(KEYS)[0]||"";
const box=document.getElementById('xBox'),tip=document.getElementById('tip');
const esc=s=>String(s).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
function save(){try{localStorage.setItem(SKEY,JSON.stringify({i:i,resp:resp}))}catch(e){}}
function say(t,slow){try{if(!t||!window.speechSynthesis)return;speechSynthesis.cancel();const u=new SpeechSynthesisUtterance(t);if(LANG)u.lang=LANG;u.rate=slow?.6:.92;speechSynthesis.speak(u)}catch(e){}}
fetch('/api/academy/examen/'+EID).then(r=>r.json()).then(d=>{
  if(d.error){box.innerHTML='<p>'+esc(d.error)+'</p>';return}
  P=d.preguntas;secs=d.secs;LANG=d.lang;KIND=d.kind;document.getElementById('xTit').textContent=d.subject+' · '+d.topic;
  resp=P.map(()=>({op:null,pasos:[''],flag:false}));
  try{const s=JSON.parse(localStorage.getItem(SKEY)||'null');if(s&&s.resp&&s.resp.length===P.length){resp=s.resp;i=Math.min(s.i||0,P.length-1)}}catch(e){}
  show();
}).catch(()=>{box.innerHTML='<p>No pude cargar el examen. Recarga la página.</p>'});
function stop(){clearInterval(timer)}
function dots(){
  document.getElementById('dots').innerHTML=P.map((q,k)=>'<span data-k="'+k+'" class="'+(resp[k].op!==null?'ok ':'')+(k===i?'cur ':'')+(resp[k].flag?'flag':'')+'">'+(k+1)+'</span>').join('');
  if(secs===0)document.querySelectorAll('#dots span').forEach(s=>{s.style.cursor='pointer';s.onclick=()=>{readSteps();i=+s.dataset.k;show()}});
}
function show(){
  stop();const q=P[i];t0=Date.now();const R=resp[i];
  document.getElementById('xProg').style.width=Math.round(100*resp.filter(r=>r.op!==null).length/P.length)+'%';
  const audio=(LANG&&q.a)?'<div class="row" style="margin-bottom:6px"><button type="button" id="hear">🔊 Escuchar</button><button type="button" id="hearSlow">🐢 Lento</button><details style="align-self:center"><summary>Ver el texto</summary><p>'+esc(q.a)+'</p></details></div>':'';
  box.innerHTML='<p class="muted">Pregunta '+(i+1)+' de '+P.length+' · nivel '+q.d+'  <button type="button" id="flagB" class="ghost" style="padding:3px 9px">'+(R.flag?'⭐ Marcada':'☆ Marcar')+'</button></p><h3>'+esc(q.q)+'</h3>'+audio+
   q.o.map((o,k)=>'<button class="opt'+(R.op===k?' sel':'')+'" data-k="'+k+'"><b>'+'ABCD'[k]+')</b> '+esc(o)+'</button>').join('')+
   '<p class="muted" style="font-size:.8rem">Atajos: A B C D para responder · Enter o → siguiente'+(secs===0?' · ← anterior':'')+'</p>'+
   '<h4>'+(KIND==='idioma'?'Tus notas o traducción (opcional)':'Tus pasos (opcional)')+'</h4><div id="steps"></div><button type="button" id="addStep">+ Nuevo paso</button>'+
   '<div class="ktabs" id="ktabs" style="margin-top:12px"></div><div class="kbd" id="kbd"></div>'+
   '<div class="row" style="margin-top:14px">'+(secs===0&&i>0?'<button id="pv">← Anterior</button>':'')+'<button id="nx">'+(i==P.length-1?'Terminar examen':'Siguiente →')+'</button><button id="fin" style="background:#7a2a2a;color:#fff">Terminar examen ahora</button></div>';
  box.querySelectorAll('.opt').forEach(b=>b.onclick=()=>pick(+b.dataset.k));
  const h=document.getElementById('hear');if(h){h.onclick=()=>say(q.a,false);document.getElementById('hearSlow').onclick=()=>say(q.a,true)}
  document.getElementById('flagB').onclick=()=>{R.flag=!R.flag;save();show()};
  drawSteps();drawKeys();dots();save();
  document.getElementById('addStep').onclick=()=>{readSteps();R.pasos.push('');drawSteps()};
  document.getElementById('nx').onclick=next;
  const pv=document.getElementById('pv');if(pv)pv.onclick=()=>{readSteps();i--;show()};
  document.getElementById('fin').onclick=()=>{const n=resp.filter(r=>r.op===null).length;if(confirm(n?('Te faltan '+n+' preguntas sin responder. ¿Terminar el examen ahora?'):'¿Terminar el examen ahora?'))finish()};
  if(secs>0){tick();timer=setInterval(tick,500)}else document.getElementById('xTime').textContent='Sin límite';
  if(LANG&&q.a&&!R.heard){R.heard=1;say(q.a,false)}
}
function pick(k){const R=resp[i];R.op=k;box.querySelectorAll('.opt').forEach(x=>x.classList.toggle('sel',+x.dataset.k===k));document.getElementById('xProg').style.width=Math.round(100*resp.filter(r=>r.op!==null).length/P.length)+'%';dots();save()}
document.addEventListener('keydown',e=>{
  if(!P.length||e.ctrlKey||e.metaKey||e.altKey)return;
  const t=e.target;if(t&&(t.tagName==='INPUT'||t.tagName==='TEXTAREA'||t.tagName==='SELECT'))return;
  const m={a:0,b:1,c:2,d:3,'1':0,'2':1,'3':2,'4':3}[e.key.toLowerCase()];
  if(m!==undefined&&m<P[i].o.length){pick(m);return}
  if(e.key==='Enter'||e.key==='ArrowRight'){e.preventDefault();next()}
  else if(e.key==='ArrowLeft'&&secs===0&&i>0){readSteps();i--;show()}
});
function tick(){const l=Math.max(0,secs-Math.floor((Date.now()-t0)/1000));const el=document.getElementById('xTime');if(!el)return;el.textContent='⏱ '+l+' s';el.style.borderColor=l<=10?'#ff7a7a':'';if(l<=0){stop();next()}}
function readSteps(){const R=resp[i];const f=[...box.querySelectorAll('#steps input')];if(f.length){R.pasos=f.map(x=>x.value);save()}}
function drawSteps(){const R=resp[i];const s=document.getElementById('steps');
  s.innerHTML=R.pasos.map((p,k)=>'<div class="step"><b>'+(k+1)+'.</b><input value="'+esc(p)+'" placeholder="Escribe un paso"></div>').join('');
  s.querySelectorAll('input').forEach(x=>{x.onfocus=()=>focus=x;x.oninput=readSteps});focus=s.querySelector('input')}
function drawKeys(){
  const tb=document.getElementById('ktabs'),kb=document.getElementById('kbd');
  if(!tab||!KEYS[tab]){tb.innerHTML='<span class="muted">Para escribir con otro alfabeto usa el teclado de tu dispositivo.</span>';kb.innerHTML='';return}
  tb.innerHTML=Object.keys(KEYS).map(k=>'<button type="button" class="'+(k===tab?'on':'')+'" data-t="'+esc(k)+'">'+esc(k)+'</button>').join('');
  tb.querySelectorAll('button').forEach(b=>b.onclick=()=>{tab=b.dataset.t;drawKeys()});
  kb.innerHTML=KEYS[tab].map((k,j)=>'<button type="button" data-j="'+j+'">'+esc(k[0])+'</button>').join('');
  kb.querySelectorAll('button').forEach(b=>{const k=KEYS[tab][+b.dataset.j];
    const show=ev=>{const r=b.getBoundingClientRect();tip.innerHTML='<b>'+esc(k[1])+'</b><br>Ej: '+esc(k[2]);tip.style.display='block';tip.style.left=Math.max(4,Math.min(r.left,innerWidth-250))+'px';tip.style.top=(r.top-56)+'px'};
    b.onmouseenter=show;b.onmouseleave=()=>tip.style.display='none';
    b.onclick=()=>{show();setTimeout(()=>tip.style.display='none',1800);ins(k[0])}});
}
const PARES={'( )':'()','[ ]':'[]','{ }':'{}','" "':'""',"' '":"''",'« »':'«»'};
function ins(s){const x=focus||box.querySelector('#steps input');if(!x)return;x.focus();
  let a=x.selectionStart,b=x.selectionEnd;if(a==null){a=b=x.value.length}
  const par=PARES[s];const txt=par||s;
  x.value=x.value.slice(0,a)+txt+x.value.slice(b);const pos=a+(par?1:txt.length);x.setSelectionRange(pos,pos);readSteps()}
function next(){readSteps();stop();if(i>=P.length-1)finish();else{i++;show()}}
function finish(){readSteps();stop();box.innerHTML='<p>Corrigiendo…</p>';
  fetch('/api/academy/examen/'+EID+'/terminar',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({respuestas:resp})})
   .then(r=>r.json()).then(d=>{if(d.ok){try{localStorage.removeItem(SKEY)}catch(e){}location.href='/academy/examen/'+EID+'/resultado'}else box.innerHTML='<p>'+esc(d.error||'Error')+'</p>'})
   .catch(()=>{box.innerHTML='<p>No se pudo enviar. Revisa tu conexión y recarga.</p>'})}
})();
</script>'''.replace('__EID__', eid).replace('__KEYS__', teclas)
    return ng_page('Examen', body, fondo=True, calm=True)


@app.route('/')
def home_selector():
    if 'user' not in session: return redirect(url_for('login'))
    return redirect(url_for('selector'))

if __name__ == '__main__':
    app.run(host='0.0.0.0', port=5000)
