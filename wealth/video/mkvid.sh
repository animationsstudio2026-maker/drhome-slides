#!/bin/bash
# usage: mkvid.sh <slides_dir> <out.mp4>   (8 slides, 2.6s each, crossfades)
D=$1; O=$2; per=2.6; fade=0.35; N=$(ls $D/*.jpg | wc -l)
dur=$(python3 -c "print(round($N*$per-($N-1)*$fade+0.5,2))")
python3 $(dirname $0)/beat.py $dur
args=""; for f in $(ls $D/*.jpg); do args="$args -loop 1 -t $per -i $f"; done
fc=""; prev="[0:v]"; off=$(python3 -c "print($per-$fade)")
for i in $(seq 1 $((N-1))); do
  fc="$fc${prev}[$i:v]xfade=transition=fade:duration=$fade:offset=$off[v$i];"; prev="[v$i]"
  off=$(python3 -c "print(round($off+$per-$fade,3))")
done
ffmpeg -y -loglevel error $args -i beat.wav -filter_complex "${fc%;}" -map "$prev" -map $N:a -c:v libx264 -preset veryfast -crf 21 -pix_fmt yuv420p -r 30 -c:a aac -b:a 128k -shortest -movflags +faststart $O
