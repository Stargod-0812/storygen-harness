"""Structural checks and contact sheets; visual judgment remains an explicit review step."""
import argparse,json,subprocess
from pathlib import Path
from PIL import Image,ImageOps,ImageDraw,ImageFont
from .render import probe,duration,FONT

def check(out,version):
    out=Path(out);timeline=json.loads((out/'timeline.json').read_text());film=out/f'film-{version}.mp4';p=probe(film)
    video=next(s for s in p['streams'] if s['codec_type']=='video');audio=next(s for s in p['streams'] if s['codec_type']=='audio')
    errors=[];captions=[c for s in timeline for c in s['captions']]
    for left,right in zip(timeline,timeline[1:]):
        if abs(left['end']-right['start'])>.001:errors.append('Scene timing gap')
    for c in captions:
        if c['end']<=c['start']:errors.append('Empty caption duration')
    for s in timeline:
        if any(c['start']<s['start']-.001 or c['end']>s['end']+.001 for c in s['captions']):errors.append('Caption outside scene')
    if abs(float(video['duration'])-timeline[-1]['end'])>.07:errors.append('Video duration mismatch')
    if abs(float(video['duration'])-float(audio['duration']))>.1:errors.append('A/V duration mismatch')
    asset_names={s['asset'] for s in timeline}|{beat['asset'] for s in timeline for beat in s.get('visual_beats',[])}
    for asset in asset_names-{'black'}:
        with Image.open(out/'assets'/f'{asset}.png') as im:
            if im.width<1280 or im.height<720:errors.append('Low resolution asset: '+asset)
    subprocess.run(['ffmpeg','-v','error','-i',str(film),'-f','null','-'],check=True)
    sheet=Image.new('RGB',(1280,204*((len(timeline)+3)//4)),(15,18,23));d=ImageDraw.Draw(sheet)
    shots=out/'qa'/version;shots.mkdir(parents=True,exist_ok=True)
    for i,s in enumerate(timeline):
        t=s['start']+min(1.5,(s['end']-s['start'])/2)
        frame=shots/f'{i:02d}-{s["id"]}.jpg'
        subprocess.run(['ffmpeg','-v','error','-y','-ss',str(t),'-i',str(film),'-frames:v','1','-update','1',str(frame)],check=True)
        sheet.paste(ImageOps.fit(Image.open(frame),(320,180)),(i%4*320,i//4*204))
        d.text((i%4*320+6,i//4*204+183),f'{i+1:02} {s["id"]} @ {t:.1f}s',fill='white')
    sheet.save(shots/'contact.jpg')
    report={'passed':not errors,'errors':errors,'duration':p['format']['duration'],'video':{k:video.get(k) for k in ['codec_name','width','height','avg_frame_rate','nb_frames']},'audio':{k:audio.get(k) for k in ['codec_name','sample_rate','channels','duration']},'captions':len(captions),'scenes':len(timeline),'visual_shots':sum(max(1,len(s.get('visual_beats',[]))) for s in timeline),'visual_review_required':True}
    (shots/'checks.json').write_text(json.dumps(report,ensure_ascii=False,indent=2));print(json.dumps(report,ensure_ascii=False,indent=2))
    if errors:raise SystemExit(1)

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--out',required=True);p.add_argument('--version',required=True);a=p.parse_args();check(a.out,a.version)
