"""Isolated CPU recognizer. Called with local model and 16 kHz mono PCM WAV."""
import json
import os
from pathlib import Path
import sys
import wave


def recognize(model_path, wav_path):
    from vosk import KaldiRecognizer, Model, SetLogLevel

    SetLogLevel(-1)
    model = Model(model_path)
    rows = []
    with wave.open(str(wav_path), "rb") as audio:
        if (audio.getnchannels(), audio.getsampwidth(), audio.getframerate()) != (1, 2, 16000):
            raise ValueError("expected mono PCM16 at 16 kHz")
        recognizer = KaldiRecognizer(model, 16000)
        recognizer.SetWords(True)

        def append(raw):
            words = json.loads(raw).get("result", [])
            # Bound each displayed span even when speech has no long pause.
            for i in range(0, len(words), 16):
                span = words[i:i+16]
                rows.append({"start": span[0]["start"], "end": span[-1]["end"],
                             "text": " ".join(w["word"] for w in span)})

        while chunk := audio.readframes(4000):
            if recognizer.AcceptWaveform(chunk):
                append(recognizer.Result())
        append(recognizer.FinalResult())
    return rows


if __name__ == "__main__":
    wav = Path(sys.argv[2]).resolve()
    # Windows Vosk 0.3.45 can fail on a non-ASCII native model filename.
    # Python changes directory using the wide-character API in this worker only.
    os.chdir(sys.argv[1])
    print(json.dumps(recognize(".", wav), ensure_ascii=True))
