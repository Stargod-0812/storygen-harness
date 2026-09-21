"""Deterministic subpixel still-image camera + timed overlays, streamed to FFmpeg."""
import bisect, hashlib, json, math, subprocess, textwrap, concurrent.futures, re
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont, ImageFilter
from .providers import MacSay, AudioFiles
FONT='/System/Library/Fonts/STHeiti Medium.ttc'

def probe(path):
    return json.loads(subprocess.check_output(['ffprobe','-v','error','-show_format','-show_streams','-of','json',str(path)]))

def duration(path): return float(probe(path)['format']['duration'])

def caption_spans(parts, audio_path, total):
    """Estimate internal cue boundaries from text weights, snapped to observed pauses.
    Not word-level forced alignment. Keep that uncertainty in timeline metadata.
    """
    if len(parts)==1:return [(parts[0],0.,total)]
    result=subprocess.run(['ffmpeg','-hide_banner','-i',str(audio_path),'-af','silencedetect=noise=-35dB:d=0.08','-f','null','-'],capture_output=True,text=True,check=True)
    pauses=[float(end)-float(length)/2 for end,length in re.findall(r'silence_end: ([0-9.]+) \| silence_duration: ([0-9.]+)',result.stderr)]
    def weight(text):return sum(.45 if c.isascii() and c.isalnum() else .5 if c in '，。！？、：；,.!? ' else 1 for c in text)
    weights=[weight(x) for x in parts];boundaries=[0.];cumulative=0.
    for i,w in enumerate(weights[:-1]):
        cumulative+=w;target=total*cumulative/sum(weights)
        available=[v for v in pauses if abs(v-target)<=.65 and v>boundaries[-1]+.35 and v<total-.35*(len(parts)-i-1)]
        boundary=min(available,key=lambda v:abs(v-target)) if available else target
        boundaries.append(max(boundaries[-1]+.05,min(total-.05*(len(parts)-i-1),boundary)))
    boundaries.append(total)
    return [(text,boundaries[i],boundaries[i+1]) for i,text in enumerate(parts)]

def prepare(project,out,audio_dir=None,provider=None):
    out=Path(out); out.mkdir(parents=True,exist_ok=True)
    tts=provider or (AudioFiles(audio_dir) if audio_dir else MacSay())
    timeline=[]; clips=[]; cursor=0.; index=0
    spoken={'Hard':'困难','CS':'计算机科学','GPA':'绩点','Intel':'英特尔','CCF A':'C C F，A','Accepted':'阿克赛普特','Offer':'录用邀请','Seed':'希德','SSP（超级特招）':'S S P，超级特招','AI':'人工智能'}
    for scene in project['scenes']:
        s=dict(scene,start=cursor,captions=[])
        for line in scene['lines']:
            speech=line
            if isinstance(tts,MacSay):
                for a,b in spoken.items(): speech=speech.replace(a,b)
            filename=out/'speech'/f'{index:03d}.wav'
            tts.synthesize(speech,filename,voice=project.get('voice','Tingting'),rate=project.get('rate',255))
            dur=duration(filename)
            parts=scene.get('subtitle_parts',[line]) if len(scene['lines'])==1 else [line]
            if ''.join(parts)!=line:raise RuntimeError('subtitle_parts must reproduce the full narration exactly')
            for caption,begin,finish in caption_spans(parts,filename,dur):
                s['captions'].append(dict(text=caption,start=cursor+begin,end=cursor+finish,alignment='pause-assisted estimate' if len(parts)>1 else 'exact audio chunk span'))
            clips.append(filename.resolve()); cursor+=dur; index+=1
        # Pause after beats, rounded to the video frame grid. Audio uses exactly same gap.
        end=math.ceil((cursor+.22)*project['fps'])/project['fps']
        silence=out/'speech'/f'gap-{s["id"]}.wav'
        subprocess.run(['ffmpeg','-v','error','-y','-f','lavfi','-i','anullsrc=r=48000:cl=mono','-t',str(end-cursor),str(silence)],check=True)
        clips.append(silence.resolve()); cursor=end
        s['end']=cursor; timeline.append(s)
    concat=out/'speech-concat.txt'
    concat.write_text(''.join("file '"+str(p).replace("'","'\\''")+"'\n" for p in clips))
    subprocess.run(['ffmpeg','-y','-v','error','-f','concat','-safe','0','-i',str(concat),'-af','loudnorm=I=-16:TP=-1.5:LRA=7','-ar','48000','-ac','2',str(out/'narration.wav')],check=True)
    (out/'narration.json').write_text(json.dumps({'provider':type(tts).__name__,'duration':cursor,'voice':project.get('voice','Tingting')}))
    (out/'timeline.json').write_text(json.dumps(timeline,ensure_ascii=False,indent=2))
    def stamp(t):
        ms=round(t*1000); return f'{ms//3600000:02}:{ms//60000%60:02}:{ms//1000%60:02},{ms%1000:03}'
    captions=[c for s in timeline for c in s['captions']]
    (out/'captions.srt').write_text('\n\n'.join(f'{i+1}\n{stamp(c["start"])} --> {stamp(c["end"])}\n{c["text"]}' for i,c in enumerate(captions)),encoding='utf-8')
    return timeline

def ease(p): return (1-math.cos(math.pi*max(0,min(1,p))))/2

def camera(im,t,dur,motion,size,config=None):
    w,h=size; iw,ih=im.size
    p=ease(t/max(dur,.01))
    if motion=='push': z=1.015+.085*p; px=.56; py=.44
    elif motion=='pull': z=1.10-.085*p; px=.56; py=.44
    else: z=1.065; px=(.2+.6*p) if motion=='pan_right' else (.8-.6*p); py=.46
    if config:
        z0,z1=config.get('zoom',[1.02,1.10]);z=max(1.,z0+(z1-z0)*p)
        px,py=config.get('focus',[.5,.5]);px=max(0,min(1,px));py=max(0,min(1,py))
    scale=max(w/iw,h/ih)*z
    cw,ch=w/scale,h/scale
    x=(iw-cw)*px; y=(ih-ch)*py
    return im.transform(size,Image.Transform.AFFINE,(1/scale,0,x,0,1/scale,y),Image.Resampling.BICUBIC)

class Graphics:
    def __init__(self,size,font,project):
        self.w,self.h=size; self.k=self.w/1920; self.font=font; self.cache={}; self.project=project
        self.shade=Image.new('RGBA',size); d=ImageDraw.Draw(self.shade)
        for y in range(self.h):
            b=max(0,(y/self.h-.69)/.31)
            top=max(0,(.21-y/self.h)/.21)
            alpha=int(155*b*b+62*top*top)
            if alpha:d.line((0,y,self.w,y),fill=(4,10,18,alpha))
    def f(self,size):return ImageFont.truetype(self.font,max(10,round(size*self.k)))
    def text(self,im,xy,txt,size,color='white',anchor='lt',stroke=0):
        ImageDraw.Draw(im).text(tuple(round(v*self.k) for v in xy),txt,font=self.f(size),fill=color,anchor=anchor,stroke_width=round(stroke*self.k),stroke_fill=(9,15,22,245),spacing=round(12*self.k))
    def overlay(self,scene,caption,accent,version,only_accent=False):
        key=(scene['id'],caption,accent,version,only_accent)
        if key in self.cache:return self.cache[key]
        im=Image.new('RGBA',(self.w,self.h)); d=ImageDraw.Draw(im)
        # Small chapter label, not a permanent large game dashboard.
        if not only_accent and self.project.get('show_chapter',True):
            d.rounded_rectangle(tuple(round(v*self.k) for v in (58,48,495,147)),radius=round(13*self.k),fill=(8,16,27,145))
            self.text(im,(80,64),self.project.get('series','人生副本'),24,(255,255,255,215))
            self.text(im,(80,102),scene['chapter'],30,(247,215,136,255))
        if caption:
            lines=[]; buf=''
            for c in caption:
                if self.f(48).getlength(buf+c)>self.w*.83:
                    lines.append(buf);buf=c
                else:buf+=c
            if buf:lines.append(buf)
            y=990-(len(lines)-1)*62
            for line in lines:
                self.text(im,(960,y),line,48,anchor='mm',stroke=3);y+=62
        if accent:
            if scene.get('layout')=='intro':
                self.text(im,(960,357),scene.get('eyebrow','人生副本 · 请选择难度'),32,(188,196,205,255),anchor='mm')
                self.text(im,(960,505),accent,116,(244,207,120,255),anchor='mm')
                self.text(im,(960,625),scene.get('subtitle',''),34,(237,239,241,255),anchor='mm')
            elif scene.get('layout')=='title':
                rows=accent.split('\n'); longest=max(len(r) for r in rows)
                fs=80 if longest<13 else 56
                fs=scene.get('title_size',fs)
                x,y=scene.get('accent_position',[1450 if scene.get('accent_side')=='right' else 105,410])
                # Local soft scrim only where large typography appears.
                scrim=Image.new('RGBA',im.size)
                sd=ImageDraw.Draw(scrim)
                for sx in range(int(self.w*.57)):
                    alpha=int(130*(1-sx/(self.w*.57))**.65)
                    sd.line((sx,int(self.h*.30),sx,int(self.h*.64)),fill=(5,12,23,alpha))
                if scene.get('accent_side')=='right':scrim=scrim.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
                scrim=scrim.filter(ImageFilter.GaussianBlur(45*self.k))
                im=Image.alpha_composite(im,scrim)
                for row in rows:
                    self.text(im,(x,y),row,fs,(250,219,145,255),stroke=1); y+=fs+24
            else:
                # Brief editorial emphasis, kept below the chapter line.
                self.text(im,(80,175),accent,42,(255,244,221,255),stroke=2)
        self.cache[key]=im
        return im

def render(project,out,timeline=None,width=None,version='v1',music=None):
    out=Path(out); supplied=timeline is not None
    timeline=timeline if supplied else json.loads((out/'timeline.json').read_text())
    current={s['id']:s for s in project['scenes']}
    if not supplied and [s['id'] for s in timeline]!=[s['id'] for s in project['scenes']]:
        raise RuntimeError('Scene order changed: run speech to rebuild timing first.')
    merged=[]
    for s in timeline:
        source=current[s['id']]
        if source['lines']!=s['lines']:raise RuntimeError('Narration changed: run speech to rebuild timing first.')
        merged_scene=dict(s,**{k:v for k,v in source.items() if k not in ['start','end','captions']})
        if source.get('accent_cue'):
            cue=next((c for c in s['captions'] if source['accent_cue'] in c['text']),None)
            if cue:
                merged_scene['accent_at']=cue['start']-s['start']+(cue['end']-cue['start'])*source.get('accent_fraction',0.)
        merged.append(merged_scene)
    timeline=merged
    if not supplied:(out/'timeline.json').write_text(json.dumps(timeline,ensure_ascii=False,indent=2))
    fps=project['fps']; w=width or project['width']; h=round(w*project['height']/project['width']/2)*2
    total=timeline[-1]['end']; size=(w,h)
    graphics=Graphics(size,project.get('font',FONT),project); images={}
    for s in timeline:
        for name in [s['asset']]+[beat['asset'] for beat in s.get('visual_beats',[])]:
            if name not in images:
                images[name]=Image.new('RGB',size,(5,8,14)) if name=='black' else Image.open(out/'assets'/f'{name}.png').convert('RGB')
    def scene_frame(scene,local):
        dur=scene['end']-scene['start'];beats=scene.get('visual_beats')
        if not beats:return camera(images[scene['asset']],local,dur,scene['motion'],size,scene.get('camera'))
        times=[b['fraction']*dur for b in beats];index=max(0,bisect.bisect_right(times,local)-1);beat=beats[index]
        end=times[index+1] if index+1<len(times) else dur;elapsed=local-times[index]
        im=camera(images[beat['asset']],elapsed,end-times[index],beat.get('motion','push'),size,beat.get('camera'))
        if index and elapsed<transition:
            prev=beats[index-1];previous=camera(images[prev['asset']],times[index]-times[index-1]+elapsed,times[index]-times[index-1],prev.get('motion','push'),size,prev.get('camera'))
            im=Image.blend(previous,im,ease(elapsed/transition))
        return im
    path=out/f'film-{version}.mp4'; temp=out/f'film-{version}.partial.mp4'
    cmd=['ffmpeg','-hide_banner','-loglevel','error','-y','-f','rawvideo','-pix_fmt','rgb24','-s',f'{w}x{h}','-r',str(fps),'-i','pipe:0','-i',str(out/'narration.wav')]
    if music:
        cmd+=['-stream_loop','-1','-i',str(music),'-filter_complex',f'[1:a]asplit=2[voice][sc];[2:a]volume={project.get("music_volume",0.30)}[m];[m][sc]sidechaincompress=threshold=0.025:ratio=6:attack=20:release=350[duck];[voice][duck]amix=inputs=2:duration=first:normalize=0,alimiter=limit=0.89[a]','-map','0:v','-map','[a]']
    else:cmd+=['-map','0:v','-map','1:a']
    cmd+=['-c:v','libx264','-preset','fast','-crf','18','-pix_fmt','yuv420p','-c:a','aac','-b:a','192k','-t',str(total),'-movflags','+faststart',str(temp)]
    starts=[s['start'] for s in timeline]; transition=max(0,min(1,project.get('transition_seconds',.34)))
    process=subprocess.Popen(cmd,stdin=subprocess.PIPE)
    def make_frame(frame):
        t=frame/fps; idx=max(0,bisect.bisect_right(starts,t)-1);s=timeline[idx];local=t-s['start']
        im=scene_frame(s,local)
        if idx and local<transition:
            prev=timeline[idx-1];pim=scene_frame(prev,prev['end']-prev['start']+local)
            im=Image.blend(pim,im,ease(local/transition))
        im=Image.alpha_composite(im.convert('RGBA'),graphics.shade)
        cap=next((c['text'] for c in s['captions'] if c['start']<=t<c['end']),None)
        accent_start=s.get('accent_at',0.)
        accent_time=local-accent_start
        accent_duration=(s['end']-s['start']) if s.get('layout')=='intro' else min(s.get('accent_duration',3.5),s['end']-s['start']-accent_start)
        accent=s.get('accent') if 0<=accent_time<accent_duration else None
        im=Image.alpha_composite(im,graphics.overlay(s,cap,None,version))
        if accent:
            layer=graphics.overlay(s,None,accent,version,True)
            alpha=min(ease(accent_time/.28),ease((accent_duration-accent_time)/.24))
            layer=layer.copy();layer.putalpha(layer.getchannel('A').point(lambda p:int(p*alpha)))
            offset=round((1-ease(accent_time/.32))*16*w/1920)
            im.alpha_composite(layer,(0,offset))
        # Fine progress rail, unobtrusive and useful for longer narratives.
        if project.get('show_progress',True):
            d=ImageDraw.Draw(im); d.rectangle((0,h-4,round(w*t/total),h),fill=(239,204,123,230))
        if t<.4:im=Image.blend(Image.new('RGBA',size,(0,0,0,255)),im,ease(t/.4))
        if total-t<.6:im=Image.blend(Image.new('RGBA',size,(0,0,0,255)),im,ease((total-t)/.6))
        return im.convert('RGB').tobytes()
    try:
        frame_count=round(total*fps)
        workers=max(1,min(4,int(project.get('render_workers',3))))
        with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
            for begin in range(0,frame_count,8):
                batch=range(begin,min(begin+8,frame_count))
                for frame,raw in zip(batch,pool.map(make_frame,batch)):
                    process.stdin.write(raw)
                    if frame%(fps*10)==0:print(f'Render {version}: {frame/fps:.0f}/{total:.0f}s',flush=True)
        process.stdin.close()
        if process.wait()!=0:raise RuntimeError('FFmpeg render failed')
        temp.replace(path)
    except BaseException:
        process.kill();process.wait();raise
    report={'version':version,'file':str(path),'duration':total,'frames':round(total*fps),'size':[w,h],'image_count':len(images)-int('black' in images),'scenes':len(timeline),'visual_shots':sum(max(1,len(s.get('visual_beats',[]))) for s in timeline),'caption_count':sum(len(s['captions']) for s in timeline),'provider':'muse-image-1.0','tts':json.loads((out/'narration.json').read_text()).get('provider') if (out/'narration.json').exists() else 'macOS say'}
    (out/f'render-{version}.json').write_text(json.dumps(report,ensure_ascii=False,indent=2))
    return path
