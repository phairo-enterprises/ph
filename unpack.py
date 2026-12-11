import lzma, hashlib, struct
from pathlib import Path
sparse=hashlib.sha256()
with lzma.open("agnos.img.xz") as packed, open("system.ext4","xb") as disk:
  def pull(n):
    data=packed.read(n)
    assert len(data)==n
    sparse.update(data)
    return data
  sig,maj,minor,hs,cs,bs,blocks,chunks,crc=struct.unpack('<IHHHHIIII',pull(28))
  assert (sig,maj,minor,hs,cs,bs)==(0xed26ff3a,1,0,28,12,4096)
  assert blocks*bs==4718592000
  for j in range(chunks):
    typ,_,cnt,length=struct.unpack('<HHII',pull(12))
    size=cnt*bs
    assert size+disk.tell()<=blocks*bs and ((typ==0xcac1 and length==12+size) or (typ==0xcac2 and length==16) or (typ==0xcac3 and length==12))
    if typ==0xcac3:
      disk.seek(size,1)
      continue
    mask=pull(4) if typ==0xcac2 else None
    while size:
      n=min(size,1024**2)
      disk.write(pull(n) if typ==0xcac1 else mask*(n//4))
      size-=n
  assert not packed.read(1) and disk.tell()==blocks*bs
  disk.truncate()
assert sparse.hexdigest()=='74ffc9c551e1f29cda897ace8a69080fe644f8039977c6885f2b48362e39b744'
with open("system.ext4","rb") as f:
    digest=hashlib.file_digest(f,'sha256').hexdigest()
assert digest=='3c271e2b3d20d2f0a8bf6555a1319f3efb12845490967d6151195174a01e912f'
print('Verified AGNOS 19.7 system',digest)
