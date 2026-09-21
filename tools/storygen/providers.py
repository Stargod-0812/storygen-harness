"""Replaceable image and speech adapters. Never persist credentials or raw API bodies."""
import base64, hashlib, json, os, subprocess, time
from pathlib import Path
import requests
from PIL import Image

class MetaImages:
    def __init__(self, key=None):
        self.key = key or os.environ.get('MODEL_API_KEY')
        if not self.key:
            raise RuntimeError('Set MODEL_API_KEY (never put it in a project file).')

    def generate(self, prompt, destination, reference=None, reasoning="high"):
        destination = Path(destination)
        references = [Path(x) for x in reference] if isinstance(reference, (list, tuple)) else ([Path(reference)] if reference else [])
        reference = references[0] if len(references)==1 else None
        fingerprint = hashlib.sha256((prompt + (''.join(hashlib.sha256(r.read_bytes()).hexdigest() for r in references)) + f'muse-image-1.0/{reasoning}/16:9').encode()).hexdigest()
        meta = destination.with_suffix('.json')
        if destination.exists() and meta.exists() and json.loads(meta.read_text()).get('fingerprint') == fingerprint:
            return destination
        payload = dict(model='muse-image-1.0', prompt=prompt, n=1, size='1792x1008', output_format='png', response_format='b64_json', reasoning_strength=reasoning, tool_enablement={'enable_web_search':False,'enable_image_search':False,'enable_shell':False})
        endpoint = 'generations'
        if references:
            endpoint = 'edits'
            payload['images'] = [{'image_url':'data:image/png;base64,' + base64.b64encode(r.read_bytes()).decode()} for r in references]
        for attempt in range(3):
            try:
                response = requests.post('https://api.meta.ai/v1/images/' + endpoint, headers={'Authorization':'Bearer '+self.key}, json=payload, timeout=(20,300))
            except requests.RequestException as exc:
                raise RuntimeError(f'Meta transport failed ({type(exc).__name__}); rerun explicitly to avoid duplicate charges.') from None
            if response.status_code in (429,500,502,503,504) and attempt < 2:
                time.sleep(min(20, 4 * 2**attempt)); continue
            if not response.ok:
                # Deliberately do not echo remote bodies or authentication headers.
                try:
                    error=response.json().get('error',{})
                    detail=str(error.get('message','')).replace(self.key,'[redacted]')[:240]
                    kind=error.get('type','unknown')
                except (ValueError,AttributeError):detail='No structured error';kind='unknown'
                raise RuntimeError(f'Meta HTTP {response.status_code} ({kind}): {detail}')
            result = response.json()
            data = base64.b64decode(result['data'][0]['b64_json'], validate=True)
            destination.parent.mkdir(parents=True, exist_ok=True)
            temp = destination.with_suffix('.tmp.png'); temp.write_bytes(data)
            with Image.open(temp) as im: im.verify()
            temp.replace(destination)
            with Image.open(destination) as saved: dimensions=saved.size
            meta.write_text(json.dumps({'fingerprint':fingerprint,'model':'muse-image-1.0','prompt':prompt,'reference':str(reference) if reference else None,'references':[str(r) for r in references],'reference_sha256':[hashlib.sha256(r.read_bytes()).hexdigest() for r in references],'usage':result.get('usage'), 'size':dimensions,'reasoning_strength':reasoning}, ensure_ascii=False, indent=2))
            return destination

class MacSay:
    def synthesize(self, text, destination, voice='Tingting', rate=255):
        destination = Path(destination)
        fingerprint=hashlib.sha256(json.dumps([text,voice,rate,'say-v1']).encode()).hexdigest()
        meta=destination.with_suffix('.json')
        if destination.exists() and meta.exists() and json.loads(meta.read_text()).get('fingerprint')==fingerprint:
            return destination
        destination.parent.mkdir(parents=True, exist_ok=True)
        temp=destination.with_suffix('.aiff')
        subprocess.run(['say','-v',voice,'-r',str(rate),'-o',str(temp),text],check=True)
        subprocess.run(['ffmpeg','-y','-v','error','-i',str(temp),'-af','silenceremove=start_periods=1:start_duration=0.02:start_threshold=-48dB,areverse,silenceremove=start_periods=1:start_duration=0.02:start_threshold=-48dB,areverse,apad=pad_dur=0.12','-ar','48000','-ac','1',str(destination)],check=True)
        temp.unlink()
        meta.write_text(json.dumps({'fingerprint':fingerprint,'text':text,'voice':voice,'rate':rate},ensure_ascii=False))
        return destination

class AudioFiles:
    """Drop-in future TTS: supply scene-aligned WAVs; renderer measures actual durations."""
    def __init__(self, folder): self.folder=Path(folder)
    def synthesize(self,text,destination,**kwargs):
        source=self.folder/Path(destination).name
        if not source.exists(): raise RuntimeError(f'Missing speech file: {source}')
        Path(destination).parent.mkdir(parents=True,exist_ok=True)
        if source.resolve()!=Path(destination).resolve():
            subprocess.run(['ffmpeg','-v','error','-y','-i',str(source),'-ar','48000','-ac','1',str(destination)],check=True)
        return Path(destination)

class MiMoSpeech:
    """MiMo default voice; optional voice design only when explicitly selected."""
    def __init__(self,key=None,voice_reference=None,description=None,mode="default"):
        self.key=key or os.environ.get('MIMO_API_KEY')
        if not self.key:raise RuntimeError('Set MIMO_API_KEY locally.')
        if mode not in ['default','design']:raise ValueError('mimo_voice_mode must be default or design')
        self.mode=mode
        self.reference=Path(voice_reference) if voice_reference else None
        self.description=description or '二十多岁的年轻男性，普通话标准，声线清亮中带一点低沉磁性。像在向朋友讲一个人生闯关故事，口语自然、清晰紧凑、语速中快，重点词有力量，句尾干净利落，不拖腔。'
    def _request(self,model,text,audio,description):
        for attempt in range(3):
            try:
                r=requests.post('https://api.xiaomimimo.com/v1/chat/completions',headers={'api-key':self.key},json={'model':model,'messages':[{'role':'user','content':description},{'role':'assistant','content':text}],'audio':audio},timeout=(20,180))
            except requests.RequestException as exc:raise RuntimeError(f'MiMo transport failed ({type(exc).__name__})') from None
            if r.status_code in [429,500,502,503,504] and attempt<2:time.sleep(3*2**attempt);continue
            if not r.ok:
                raise RuntimeError(f'MiMo HTTP {r.status_code}; check model access or rate limits.')
            try:return base64.b64decode(r.json()['choices'][0]['message']['audio']['data'],validate=True)
            except (KeyError,ValueError,IndexError,TypeError):raise RuntimeError('MiMo did not return valid audio data') from None
    def design(self,text,destination):
        destination=Path(destination)
        if destination.exists():self.reference=destination;return destination
        data=self._request('mimo-v2.5-tts-voicedesign',text,{'format':'wav','optimize_text_preview':False},self.description)
        destination.parent.mkdir(parents=True,exist_ok=True);destination.write_bytes(data)
        subprocess.run(['ffmpeg','-v','error','-i',str(destination),'-f','null','-'],check=True)
        destination.with_suffix('.json').write_text(json.dumps({'model':'mimo-v2.5-tts-voicedesign','description':self.description,'text':text},ensure_ascii=False,indent=2))
        self.reference=destination;return destination
    def synthesize(self,text,destination,**kwargs):
        destination=Path(destination);meta=destination.with_suffix('.json')
        model='mimo-v2.5-tts' if self.mode=='default' else 'mimo-v2.5-tts-voiceclone'
        audio={'format':'wav','voice':'mimo_default'}
        identity='mimo_default'
        if self.mode!='default':
            if not self.reference or not self.reference.exists():raise RuntimeError('Missing explicitly selected designed voice reference')
            refbytes=self.reference.read_bytes();encoded=base64.b64encode(refbytes)
            if len(encoded)>10_000_000:raise RuntimeError('MiMo voice reference exceeds 10MB base64 limit')
            audio['voice']='data:audio/wav;base64,'+encoded.decode();identity=hashlib.sha256(refbytes).hexdigest()
        fingerprint=hashlib.sha256((text+self.description+identity+model).encode()).hexdigest()
        if destination.exists() and meta.exists() and json.loads(meta.read_text()).get('fingerprint')==fingerprint:return destination
        data=self._request(model,text,audio,self.description)
        destination.parent.mkdir(parents=True,exist_ok=True);temp=destination.with_suffix('.raw.wav');temp.write_bytes(data)
        subprocess.run(['ffmpeg','-v','error','-y','-i',str(temp),'-af','silenceremove=start_periods=1:start_duration=0.02:start_threshold=-50dB,areverse,silenceremove=start_periods=1:start_duration=0.02:start_threshold=-50dB,areverse,apad=pad_dur=0.12','-ar','48000','-ac','1',str(destination)],check=True)
        temp.unlink();meta.write_text(json.dumps({'fingerprint':fingerprint,'model':model,'voice_mode':self.mode,'text':text,'description':self.description},ensure_ascii=False,indent=2))
        return destination
