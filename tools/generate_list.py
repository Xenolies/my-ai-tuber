import os
import glob
import torch
from transformers import WhisperProcessor, WhisperForConditionalGeneration
import librosa

SPEAKER_NAME = "nene"
LANGUAGE = "ja-JP"
LANG_TAG = "ja"

AUDIO_DIR = os.path.dirname(os.path.abspath(__file__))
OUTPUT_LIST = os.path.join(AUDIO_DIR, f"{SPEAKER_NAME}.list")
FAILED_DIR = os.path.join(AUDIO_DIR, "failed")

MODEL_PATH = os.path.abspath(os.path.join(AUDIO_DIR, "..", "..", "asr"))


def load_model():
    device = "cuda" if torch.cuda.is_available() else "cpu"
    print(f"加载模型: {MODEL_PATH}  (device={device})")
    processor = WhisperProcessor.from_pretrained(MODEL_PATH)
    model = WhisperForConditionalGeneration.from_pretrained(MODEL_PATH).to(device)
    model.eval()
    forced_decoder_ids = processor.get_decoder_prompt_ids(language=LANG_TAG, task="transcribe")
    return processor, model, forced_decoder_ids, device


def transcribe(processor, model, forced_decoder_ids, device, file_path):
    audio, _ = librosa.load(file_path, sr=16000, mono=True)
    if audio.size == 0:
        return None

    inputs = processor(audio, sampling_rate=16000, return_tensors="pt")
    input_features = inputs.input_features.to(device)

    with torch.no_grad():
        predicted_ids = model.generate(
            input_features,
            forced_decoder_ids=forced_decoder_ids,
            max_new_tokens=440,
        )
    text = processor.batch_decode(predicted_ids, skip_special_tokens=True)[0]
    return text.strip()


def main():
    wav_files = sorted(glob.glob(os.path.join(AUDIO_DIR, "*.wav")))
    if not wav_files:
        print("未找到 wav 文件")
        return

    os.makedirs(FAILED_DIR, exist_ok=True)
    processor, model, forced_decoder_ids, device = load_model()

    print(f"共找到 {len(wav_files)} 个 wav 文件，开始识别...")

    results = []
    failed_count = 0
    for i, wav_path in enumerate(wav_files, 1):
        filename = os.path.basename(wav_path)
        print(f"[{i}/{len(wav_files)}] {filename}", end=" ")

        try:
            text = transcribe(processor, model, forced_decoder_ids, device, wav_path)
        except Exception as e:
            text = None
            print(f"\n  异常: {e}")

        if text:
            print(f"-> {text}")
            rel_path = f"./raw/{SPEAKER_NAME}/{filename}"
            results.append(f"{rel_path}|{SPEAKER_NAME}|{LANGUAGE}|{text}")
        else:
            failed_count += 1
            dest = os.path.join(FAILED_DIR, filename)
            os.rename(wav_path, dest)
            print(f"  -> 已移动到 failed/")

    with open(OUTPUT_LIST, 'w', encoding='utf-8') as f:
        f.write("\n".join(results) + "\n")

    print(f"\n完成！成功 {len(results)}/{len(wav_files)} 条，失败 {failed_count} 条（已移至 failed/ 目录）")
    print(f"输出文件: {OUTPUT_LIST}")


if __name__ == '__main__':
    main()
