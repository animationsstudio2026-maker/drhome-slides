import numpy as np, wave, sys
sr=44100; bpm=140; beat=60/bpm; dur=float(sys.argv[1]) if len(sys.argv)>1 else 22
n=int(sr*dur); out=np.zeros(n)
def add(sig,t):
    i=int(t*sr); j=min(n,i+len(sig)); 
    if i<n: out[i:j]+=sig[:j-i]
def kick():
    t=np.arange(int(sr*0.35))/sr; f=50+120*np.exp(-t*30)
    return np.sin(2*np.pi*np.cumsum(f)/sr)*np.exp(-t*7)*0.9
def b808(freq,l):
    t=np.arange(int(sr*l))/sr; s=np.tanh(2.5*np.sin(2*np.pi*freq*t))*np.exp(-t*1.2)*0.5; return s
def hat():
    t=np.arange(int(sr*0.05))/sr; return np.random.randn(len(t))*np.exp(-t*90)*0.12
def bell(freq):
    t=np.arange(int(sr*0.4))/sr; return (np.sin(2*np.pi*freq*t)+0.5*np.sin(2*np.pi*freq*2.76*t))*np.exp(-t*6)*0.12
notes=[55,55,65.4,49]  # A1 A1 C2 G1 dark progression
bars=int(dur/(beat*4))+1
mel=[440,523.25,493.88,392,440,349.23,392,329.63]
for b in range(bars):
    t0=b*beat*4
    for k in (0,2.5): add(kick(),t0+k*beat)
    add(b808(notes[b%4],beat*3.5),t0)
    for h in range(16):
        add(hat()*(1.4 if h%4==2 else 1),t0+h*beat/4)
    if b>=1:
        for i in range(8): add(bell(mel[(i+b)%8]),t0+i*beat/2)
# fade in/out, normalize
fi=int(sr*0.3); out[:fi]*=np.linspace(0,1,fi); fo=int(sr*1.2); out[-fo:]*=np.linspace(1,0,fo)
out=out/np.max(np.abs(out))*0.85
d=(out*32767).astype(np.int16)
w=wave.open('beat.wav','wb'); w.setnchannels(1); w.setsampwidth(2); w.setframerate(sr); w.writeframes(d.tobytes()); w.close()
