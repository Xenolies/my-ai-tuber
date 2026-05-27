import pyaudio
audio = pyaudio.PyAudio()
for i in range(audio.get_device_count()):
   device_info = audio.get_device_info_by_index(i)
   print(f"设备 {i}: {device_info['name']}, 支持采样率: {device_info['defaultSampleRate']}")