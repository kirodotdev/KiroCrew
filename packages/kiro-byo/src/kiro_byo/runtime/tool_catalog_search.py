"""Deterministic Unicode catalogue search; no permission or execution authority."""
from __future__ import annotations
import unicodedata

# Curated exact capability aliases, not a translation service. Native only.
# Covers the Crew 0.15.0-rc.3 application locales (en, zh-CN, hi, es,
# fr, bn, pt, ru, de, ja, ko, it), plus BYO zh-TW. These are convenience
# synonyms, not a language whitelist; canonical names work in any language.
NATIVE_ALIASES = {
    "transcribe_audio": ("语音转录", "音频转录", "語音轉錄", "音訊轉錄", "音声文字起こし", "音声認識", "文字起こし", "음성 전사", "음성 인식", "audio", "音频", "音聲", "音声", "오디오", "ASR", "transcribe audio", "speech recognition", "transcribir audio", "transcription audio", "transcrever áudio", "распознавание речи", "аудиотранскрипция", "Audio transkribieren", "Spracherkennung", "trascrivere audio", "ऑडियो का लिप्यंतरण", "वाक् पहचान", "অডিও প্রতিলিপি", "কথা শনাক্তকরণ"),
    "generate_image": ("图像生成", "生成图片", "圖像生成", "生成圖片", "画像生成", "イラスト生成", "이미지 생성", "그림 생성", "generate image", "image generation", "generar imagen", "generar una imagen", "générer une image", "gerar imagem", "gerar uma imagem", "генерация изображений", "создать изображение", "Bild erstellen", "Bild generieren", "generare un'immagine", "छवि बनाएं", "चित्र बनाओ", "ছবি তৈরি", "চিত্র তৈরি"),
    "analyze_image": ("图像分析", "图片识别", "圖像分析", "圖片識別", "画像分析", "画像認識", "이미지 분석", "이미지 인식", "image analysis", "analyze image", "OCR", "analizar imagen", "analyser une image", "analisar imagem", "анализ изображения", "Bild analysieren", "Bildanalyse", "analizzare immagine", "छवि विश्लेषण", "ছবি বিশ্লেষণ"),
    "synthesize_speech": ("语音合成", "文字转语音", "朗读", "語音合成", "文字轉語音", "朗讀", "音声合成", "読み上げ", "음성 합성", "읽어 줘", "audio", "音频", "音聲", "音声", "오디오", "TTS", "text to speech", "read aloud", "síntesis de voz", "leer en voz alta", "synthèse vocale", "lire à voix haute", "síntese de voz", "ler em voz alta", "синтез речи", "прочитай вслух", "Sprachsynthese", "vorlesen", "sintesi vocale", "leggere ad alta voce", "वाक् संश्लेषण", "ज़ोर से पढ़ो", "বাক্ সংশ্লেষণ", "পড়ে শোনাও"),
    "video_task": ("视频生成", "影片生成", "視頻生成", "動画生成", "동영상 생성", "video generation", "generate video", "generar video", "générer une vidéo", "gerar vídeo", "генерация видео", "Video erstellen", "Video generieren", "generare video", "वीडियो बनाएं", "ভিডিও তৈরি"),
    "semantic_search": ("语义搜索", "语义检索", "語義搜尋", "語義檢索", "意味検索", "セマンティック検索", "의미 검색", "semantic search", "embedding", "rerank", "búsqueda semántica", "recherche sémantique", "busca semântica", "семантический поиск", "semantische Suche", "ricerca semantica", "अर्थगत खोज", "অর্থভিত্তিক অনুসন্ধান"),
    "extract_structured": ("结构化提取", "結構化擷取", "情報抽出", "構造化データ抽出", "구조화 추출", "structured extraction", "extract json", "extracción estructurada", "extraction structurée", "extração estruturada", "структурированное извлечение", "strukturierte Extraktion", "estrazione strutturata", "संरचित निष्कर्षण", "কাঠামোবদ্ধ তথ্য আহরণ"),
    "consult_text": ("文本生成", "模型咨询", "文字生成", "模型諮詢", "テキスト生成", "モデル相談", "텍스트 생성", "모델 상담", "consult model", "text generation", "consultar otro modelo", "consulter un autre modèle", "consultar outro modelo", "консультация модели", "anderes Modell fragen", "consultare un altro modello", "दूसरे मॉडल से पूछो", "অন্য মডেলকে জিজ্ঞাসা"),
}

MEDIA_TASK_ALIASES = {
    "music_generation": ("音乐生成", "音乐", "音樂生成", "音樂", "音楽生成", "음악 생성", "music", "music generation", "generar música", "générer de la musique", "gerar música", "генерация музыки", "Musik generieren", "generare musica", "संगीत बनाएं", "সঙ্গীত তৈরি"),
    "audio_generation": ("音效", "音频生成", "音訊生成", "音聲生成", "音声生成", "오디오 생성", "sound effects", "audio generation", "efectos de sonido", "effets sonores", "efeitos sonoros", "звуковые эффекты", "Soundeffekte", "effetti sonori", "ध्वनि प्रभाव", "শব্দ প্রভাব"),
    "image_edit": ("图像编辑", "图片编辑", "圖像編輯", "圖片編輯", "影像編輯", "画像編集", "이미지 편집", "image edit", "image editing", "editar imagen", "modifier une image", "editar imagem", "редактирование изображения", "Bild bearbeiten", "modificare immagine", "छवि संपादित करें", "ছবি সম্পাদনা"),
    "video_edit": ("视频编辑", "影片編輯", "視頻編輯", "動画編集", "비디오 편집", "video edit", "video editing", "editar video", "modifier une vidéo", "editar vídeo", "редактирование видео", "Video bearbeiten", "modificare video", "वीडियो संपादित करें", "ভিডিও সম্পাদনা"),
    "world_generation": ("世界模型", "世界生成", "三维场景", "三維場景", "ワールド生成", "월드 생성", "world generation", "glb", "escena 3d", "scène 3d", "cena 3d", "3d сцена", "3d Szene", "scena 3d", "त्रिआयामी दृश्य", "ত্রিমাত্রিক দৃশ্য"),
}


def normalize(value: str) -> str:
    folded = unicodedata.normalize("NFKC", value).casefold()
    return " ".join("".join(c if c.isalnum() or unicodedata.category(c).startswith("M") else " "
                            for c in folded).split())

def prepare_score(query: str):
    """Prepare query-only terms once per catalogue search; no cross-request cache."""
    q = normalize(query[:500])
    words = set(q.split())
    cjk_words = {w for w in words if len(w) >= 2 and any(
        unicodedata.name(c, "").startswith(("CJK", "HIRAGANA", "KATAKANA", "HANGUL"))
        for c in w
    )}

    def field_score(field: str, weight: int) -> int:
        terms = set(field.split())
        matches = sum(w in terms or (w in cjk_words and w in field) for w in words)
        return weight * (matches + int(matches == len(words))) if matches else 0

    def rank(name: str, public_name: str, description: str, schema: str = "", aliases=()) -> int:
        if not q:
            return 0
        names = (normalize(name), normalize(public_name), *(normalize(a) for a in aliases))
        if q in names:
            return 1000
        # Aliases are alternative names, not cumulative popularity votes.
        points = max(field_score(n, 80) for n in names)
        points += field_score(normalize(description), 30) + field_score(normalize(schema), 10)
        return min(999, points)

    return rank


def score(query: str, name: str, public_name: str, description: str, schema: str = "", aliases=()) -> int:
    return prepare_score(query)(name, public_name, description, schema, aliases)


def specialist_score(query: str, name: str, description: str, *, aliases=()) -> int:
    """Match native aliases inside sentences, without applying native aliases to MCP ranking.

    Exact canonical names/aliases still win. A phrase hit only loads a tool
    definition, never authorizes a call. Use Unicode word boundaries for
    spaced scripts and substring matching for unsegmented CJK/Japanese.
    """
    points = score(query, name, name, description, aliases=aliases)
    if points == 1000:
        return points
    q = normalize(query[:500])
    for raw in aliases:
        alias = normalize(raw)
        if len(alias) < 2:
            continue
        unsegmented = any(unicodedata.name(c, "").startswith(("CJK", "HIRAGANA", "KATAKANA")) for c in alias)
        if (alias in q if unsegmented else f" {alias} " in f" {q} "):
            points = max(points, 400 + min(100, len(alias)))
    return points
