"""Terminal modes: text chat, and voice chat using your computer's mic and speakers."""

import re
import sys

from .brain import Jarvis

WAKE_WORDS = ("jarvis",)
EXIT_WORDS = {"exit", "quit", "goodbye", "bye", "goodbye jarvis", "bye jarvis"}


def chat() -> None:
    jarvis = Jarvis()
    print("Jarvis online. Type your message (or 'exit' to quit).\n")
    while True:
        try:
            text = input("You: ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            break
        if not text:
            continue
        if text.lower() in EXIT_WORDS:
            print("Jarvis: Until next time.")
            break
        print("Jarvis: ", end="", flush=True)
        for chunk in jarvis.ask(text):
            print(chunk, end="", flush=True)
        print("\n")


def voice(wake_word: bool = False) -> None:
    try:
        import pyttsx3
        import speech_recognition as sr
    except ImportError:
        sys.exit("Voice mode needs extra packages. Run:  pip install -r requirements-voice.txt")

    jarvis = Jarvis()
    tts = pyttsx3.init()
    tts.setProperty("rate", 185)

    def say(text: str) -> None:
        text = re.sub(r"[*#`_>]", "", text)
        print(f"Jarvis: {text}")
        tts.say(text)
        tts.runAndWait()

    recognizer = sr.Recognizer()
    recognizer.pause_threshold = 0.8
    try:
        mic = sr.Microphone()
    except (OSError, AttributeError):
        sys.exit("No microphone found (or PyAudio isn't installed). See README > Voice in the terminal.")

    with mic as source:
        print("Calibrating for background noise...")
        recognizer.adjust_for_ambient_noise(source, duration=1)

    say("Jarvis online. " + ("Say 'Jarvis' followed by your request." if wake_word else "How can I help?"))

    while True:
        with mic as source:
            print("(listening...)")
            try:
                audio = recognizer.listen(source, timeout=None, phrase_time_limit=30)
            except KeyboardInterrupt:
                break
        try:
            text = recognizer.recognize_google(audio).strip()
        except sr.UnknownValueError:
            continue
        except sr.RequestError:
            say("My speech recognition service isn't reachable right now.")
            continue

        print(f"You: {text}")
        lowered = text.lower()
        if wake_word:
            hit = next((w for w in WAKE_WORDS if w in lowered), None)
            if not hit:
                continue
            text = text[lowered.index(hit) + len(hit):].strip(" ,.!?") or "Hello"
            lowered = text.lower()
        if lowered.strip(" .!") in EXIT_WORDS:
            say("Goodbye.")
            break

        reply = "".join(jarvis.ask(text, voice=True))
        say(reply)
