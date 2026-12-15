"""Small talk: a greeting is the coach's own answer, not a web search.

A greeting is no question: sending it to search returned a dictionary entry for
"Salaam" instead of the coach. The coach answers it itself, in the language it
was said in, and asks for the game.
"""
from __future__ import annotations

from typing import Dict, Optional, Tuple

from .utils import collapse

# The ways a player says hello, in every language the coach answers in. A Latin
# "salam" or "salaam" comes from a Persian speaker too.
GREETINGS: Dict[str, Tuple[str, ...]] = {
    "fa": ("سلام", "سلام علیکم", "درود", "هی", "های", "صبح بخیر", "شب بخیر", "salam", "salaam", "salam alaikom"),
    "en": ("hi", "hello", "hey", "yo", "good morning", "good evening", "how are you"),
    "ar": ("مرحبا", "السلام عليكم", "أهلا", "اهلا"),
    "es": ("hola", "buenos dias", "buenas"),
    "fr": ("bonjour", "salut", "coucou"),
    "de": ("hallo", "guten tag", "servus"),
    "ru": ("привет", "здравствуйте", "добрый день"),
    "tr": ("merhaba", "selam", "iyi günler"),
    "pt": ("olá", "ola", "bom dia"),
    "it": ("ciao", "buongiorno", "salve"),
    "zh": ("你好", "您好", "嗨"),
    "ja": ("こんにちは", "こんばんは", "やあ"),
    "ko": ("안녕", "안녕하세요"),
    "hi": ("नमस्ते", "हैलो"),
    "id": ("halo", "selamat pagi"),
    "th": ("สวัสดี",),
    "vi": ("xin chào", "chào bạn"),
    "nl": ("hoi", "goedemorgen"),
    "pl": ("cześć", "dzien dobry"),
    "uk": ("привіт", "добрий день"),
    "he": ("שלום",),
}

REPLIES: Dict[str, str] = {
    "fa": "سلام! من مربی بازی‌های Aigameria هستم. اسم بازی‌ات را بگو و بگو دنبال چه چیزی هستی تا قدم‌به‌قدم کمکت کنم.",
    "en": "Hey! I'm Aigameria's gaming coach. Tell me the game and what you're working on, and I'll take you through it step by step.",
    "ar": "مرحبا! أنا مدرب الألعاب في Aigameria. أخبرني باسم اللعبة وما تحتاجه وسأشرحه لك خطوة بخطوة.",
    "es": "¡Hola! Soy el entrenador de juegos de Aigameria. Dime el juego y qué necesitas y te lo explico paso a paso.",
    "fr": "Salut ! Je suis le coach de jeux d'Aigameria. Dis-moi le jeu et ce que tu veux travailler.",
    "de": "Hallo! Ich bin Aigamerias Spielcoach. Sag mir das Spiel und was du brauchst.",
    "ru": "Привет! Я игровой тренер Aigameria. Назови игру и что нужно — разберу по шагам.",
    "tr": "Merhaba! Ben Aigameria'nın oyun koçu. Oyunu ve neye ihtiyacın olduğunu söyle.",
    "pt": "Olá! Sou o treinador de jogos da Aigameria. Diga o jogo e o que precisa.",
    "it": "Ciao! Sono il coach di giochi di Aigameria. Dimmi il gioco e cosa ti serve.",
    "zh": "你好！我是 Aigameria 的游戏教练。告诉我游戏和你想解决的问题。",
    "ja": "こんにちは！Aigameria のゲームコーチです。ゲーム名と知りたいことを教えてください。",
    "ko": "안녕하세요! Aigameria 게임 코치입니다. 게임 이름과 필요한 것을 알려주세요.",
    "hi": "नमस्ते! मैं Aigameria का गेमिंग कोच हूँ। गेम और जो चाहिए बताओ।",
    "id": "Halo! Saya pelatih game Aigameria. Sebutkan gamenya dan apa yang kamu butuhkan.",
}


def greeting_reply(text: str, language: str = "en") -> Optional[Tuple[str, str]]:
    """The coach's own answer to a greeting, and the language it is in."""
    said = collapse(text).lower().strip(" \t.!?؟,،")
    if not said:
        return None
    words = said.split()
    if len(words) > 4:
        return None
    for code, tokens in GREETINGS.items():
        for token in tokens:
            if said == token or (words and words[0] == token):
                return REPLIES.get(code, REPLIES["en"]), code
    return None
