#!/usr/bin/env python3
"""Deterministic original instrumental bed. Stdlib only; no TTS/music API claim."""
import argparse,array,json,math,wave
from pathlib import Path
p=argparse.ArgumentParser();p.add_argument('--out',required=True,type=Path);p.add_argument('--duration',type=float,required=True);p.add_argument('--bpm',type=float,default=84);a=p.parse_args()
sr=24000;n=math.ceil(a.duration*sr);left=array.array('f',[0])*n;right=array.array('f',[0])*n;beat=60/a.bpm
chords=[[50,53,57,62],[46,50,53,58],[41,45,48,53],[48,52,55,60]]
def note(start,length,midi,gain,pan,kind):
 start_i=round(start*sr);length_i=min(round(length*sr),n-start_i)
 if length_i<=0:return
 f=440*2**((midi-69)/12);phase=2*math.pi*f/sr
 for i in range(length_i):
  t=i/sr;attack=min(1,t/.018);release=min(1,(length_i-i)/(.08*sr));env=attack*release*math.exp(-t/(1.15 if kind=='pad' else .30))
  tone=math.sin(phase*i)+.18*math.sin(2*phase*i)+.035*math.sin(3*phase*i)
  v=gain*env*tone;left[start_i+i]+=v*math.sqrt((1-pan)/2);right[start_i+i]+=v*math.sqrt((1+pan)/2)
bar=0
while bar*4*beat<a.duration:
 start=bar*4*beat;chord=chords[bar%4];energy=.5 if start<8 else .78 if start<a.duration*.65 else 1.
 note(start,3.8*beat,chord[0]-12,.105*energy,0,'pad')
 for j,midi in enumerate(chord):note(start,3.5*beat,midi,.022*energy,(j-1.5)/3,'pad')
 pattern=[0,2,1,3,2,1,3,2]
 for step,key in enumerate(pattern):note(start+step*.5*beat,.72*beat,chord[key]+12,.065*energy,(-.3 if step%2 else .3),'pluck')
 bar+=1
samples=array.array('h')
for i in range(n):
 t=i/sr;fade=min(1,t/2,max(0,(a.duration-t)/3))
 for ch in [left,right]:samples.append(round(max(-.95,min(.95,ch[i]*fade))*32767))
a.out.parent.mkdir(parents=True,exist_ok=True)
with wave.open(str(a.out),'wb') as f:f.setnchannels(2);f.setsampwidth(2);f.setframerate(sr);f.writeframes(samples.tobytes())
a.out.with_suffix('.json').write_text(json.dumps({'type':'original procedural instrumental','generator':'storygen music.py','duration':a.duration,'bpm':a.bpm,'sample_rate':sr,'progression':'Dm Bb F C','instruments':'soft harmonic pluck, low bass, quiet pad','not_a_tts_music_generation_result':True},indent=2))
print(a.out)
