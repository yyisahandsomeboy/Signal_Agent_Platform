function front
root = getenv('IQ_ROOT');
out = getenv('IQ_WORK');
fs = str2double(getenv('IQ_FS'));
addpath(fullfile(root,'upstream','matlab','baseline'), fullfile(root,'upstream','matlab','protocol_receiver'));
a = author_sequences(fullfile(root,'upstream'));
c = slproto.coordinates(); opt = slproto.defaultOptions(); opt.scan_second_header = false;
fid = fopen(fullfile(out,'input.cf32'),'r','ieee-le');
assert(fid>=0); x = fread(fid,[2 Inf],'single=>single'); fclose(fid);
v=complex(x(1,:),x(2,:)).'; clear x;
ns = numel(v);
[p,q] = rat(480e6/fs,1e-11);
assert(max(p,q)<=10000,'Unsupported sample-rate conversion ratio');
if p~=q, v=resample(v,p,q,24); end
% MATLAB resample compensates the symmetric FIR delay and aligns sample zero.
v=v-mean(v);
nominal = 480e6;
[starts,quality]=scanSSS(v,a.sss);
fprintf('SCAN %d candidate frames in %d samples\n',numel(starts),ns);
w = fullfile(out,'soft'); if ~isfolder(w),mkdir(w);end
pn_names = {'paper_v2_480MHz_capture','utexas_verified_pairclock'};
pn=cellfun(@slproto.pnReference,pn_names,'UniformOutput',false);
hide5=any(str2double(split(getenv('IQ_HIDE_MCS'),','))==5);
frames = {}; rejected = {}; maxNumCompThreads(3);
for i=1:numel(starts)
   start=starts(i);
   base=struct('raw_start',round((start-1)*q/p),'sync_score',quality(i), ...
       'raw_end',ceil((start-1+302*2112)*q/p));
   if start + 302*2112-1 > numel(v)
       base.reason='trailing_partial_frame'; rejected{end+1}=base; continue; %#ok<AGROW>
   end
   [grid,metrics]=fftGrid(v,start,a);
   accepted=false;
   for j=1:numel(pn)
       after=grid.*conj(pn{j});
       z=reshape(after(c.payload_rows,2:301),[],1);
       for sign=[-1 1]
           candidate=sign*z;
           first=slproto.decodeGroup(candidate,0,2,opt);
           if first.accepted && first.fields.role_bit==0
               accepted=true; break;
           end
       end
       if accepted,break;end
   end
   if ~accepted
       base.reason='configuration_header_rejected';base.receiver=metrics;
       rejected{end+1}=base; continue; %#ok<AGROW>
   end
   if hide5
       h=independentSecond(candidate,first,opt);
   else
       h=slproto.findHeaders(candidate,opt);
       if ~h.second_unique
           expanded=opt; expanded.scan_second_header=true;
           h=slproto.findHeaders(candidate,expanded);
       end
   end
   base.receiver=metrics;base.pn_model=pn_names{j};base.polarity=sign;
   base.first=thin(h.first);base.second=[];
   if h.second_unique,base.second=thin(h.second_candidates);end
   idx=numel(frames);base.soft_ref=sprintf('soft/frame-%05d.cf32',idx);
   f=fopen(fullfile(out,base.soft_ref),'w','ieee-le');assert(f>=0);
   fwrite(f,[real(candidate).';imag(candidate).'],'single');fclose(f);
   frames{end+1}=base; %#ok<AGROW>
   fprintf('FRAME %d start_raw=%d CFO=%.1f Hz CRC=%d/%d EVM=%.3f\n',idx,base.raw_start,metrics.cfo_hz,h.first.accepted,h.second_unique,metrics.pilot_evm);
end
meta=struct('sample_count',ns,'scan_start',0,'scan_end',ns,'resample_p',p,'resample_q',q, ...
    'sample_rate_hz',fs,'processing_rate_hz',nominal,'frames',{frames},'rejected',{rejected});
f=fopen(fullfile(out,'frontend.json.part'),'w');fwrite(f,jsonencode(meta),'char');fclose(f);
movefile(fullfile(out,'frontend.json.part'),fullfile(out,'frontend.json'));
end

function [starts,scores]=scanSSS(v,ref)
% Whole-file SSS matched filtering on both 480 MHz sampling phases. Overlap is
% used only for convolution, candidate starts belong to a single scan block.
ref=double(ref(:));
L=numel(ref); energy=sum(abs(ref).^2);
hits=[]; merits=[]; block=2^18;
for parity=1:2
  x=v(parity:2:end); n=numel(x);
  for k=1:block:n-L+1
    stop=min(n-L+1,k+block-1); z=double(x(k:stop+L-1));
    M=2^nextpow2(numel(z));
    fz=fft(z,M); curve=zeros(stop-k+1,1);
    for hz=[0 -234375 234375 -468750 468750]
       template=ref.*exp(2j*pi*hz*(0:L-1)'/240e6);
       corr=ifft(fz.*conj(fft(template,M)));
       curve=max(curve,abs(corr(1:numel(curve))));
    end
    powers=[0;cumsum(abs(z).^2)]; count=stop-k+1;
    score=curve./sqrt(max(eps,powers(L+1:end)-powers(1:end-L))*energy);
    if ~any(score>=.36),continue;end
    [val,loc]=findpeaks(score,'MinPeakHeight',.36,'MinPeakDistance',L);
    % findpeaks skips block endpoints.
    if score(1)>=.36,loc=[1;loc(:)];val=[score(1);val(:)];end
    if count>1 && score(end)>=.36,loc=[loc(:);count];val=[val(:);score(end)];end
    hits=[hits; parity + 2*(k+loc(:)-2) - 2112]; merits=[merits; val(:)]; %#ok<AGROW>
  end
end
[~,order]=sort(merits,'descend');keep=[];
for i=order(:).'
   if isempty(keep)||all(abs(hits(keep)-hits(i))>2112),keep(end+1)=i;end %#ok<AGROW>
end
[starts,idx]=sort(hits(keep)); scores=merits(keep(idx));
end

function [grid,m]=fftGrid(v,start,a)
% CFO comes from a circular-prefix measurement over the current frame.
base=start+2112*(1:301); cp=base+(16:63).';
coherent=sum(conj(double(v(cp))).*double(v(cp+2048)),'all');
principal=angle(coherent)*480e6/(2*pi*2048);
% Resolve the CP phase ambiguity using an independent known SSS template.
sss=double(v(base(1)+2*(0:numel(a.sss)-1)')); t=(0:numel(sss)-1)'/240e6;
offsets=principal+(-4:4)*480e6/2048;
[~,best]=max(abs((conj(a.sss).*sss).'*exp(-2j*pi*t*offsets)));
cfo=offsets(best);
early=20; pos=base+64-early+(0:2047).';
blocks=double(v(pos)).*exp(-2j*pi*cfo*(pos-start)/480e6);
F=fft(blocks,[],1)/64;
Y=F([1:512,1537:2048],:).*exp(2j*pi*a.freq*early/2048);
[~,order]=sort(a.freq(a.active)); rows=a.active(order);
H=sgolayfilt(Y(rows,1)./a.sss_grid(rows),3,21);
H=max(abs(H),.04*median(abs(H))).*exp(1j*angle(H));
grid=complex(zeros(1024,301));grid(rows,:)=Y(rows,:)./H;
fit=a.fit(:);k=a.freq(fit); obs=grid(fit,2:end)./a.pilots(fit,2:end);
left=k<0; neg=unwrap(angle(mean(obs(left,:),1)));pos=unwrap(angle(mean(obs(~left,:),1)));
slope=(pos-neg)/(mean(k(~left))-mean(k(left)));phase=neg-mean(k(left))*slope;
grid(:,2:end)=grid(:,2:end).*exp(-1j*(phase+a.freq*slope));
err=grid(a.eval,2:end)-a.pilots(a.eval,2:end);
drift=slope*2048/(2*pi);
coef=polyfit(0:299,drift,1);
m=struct('cfo_hz',cfo,'sfo_phase_slope_ppm',coef(1)*1e6/2112,'pilot_evm',sqrt(mean(abs(err).^2,'all')), ...
    'drift_span_processing_samples',max(drift)-min(drift));
end

function h=thin(h)
h=rmfield(h,{'blocks','word_bits'});
end

function h=independentSecond(z,first,opt)
% Sealed first MCS profile: locate the next configuration header directly
% from the known BCC prefix; no lookup of resources per unknown unit.
pattern=logical(slproto.bccEncode([0 0 1 1 0 1 0 0]));
b=double(real(z(:))<0); err=conv(b,flipud(1-2*double(pattern)),'valid')+nnz(pattern);
starts=find(err<=opt.prefix_max_bit_errors)-1;starts=starts(starts>first.end_r0);
[~,order]=sort(err(starts+1));starts=starts(order);
second=struct([]);checked=0;
for start=starts(:).'
   if start+114>numel(z),continue;end
   checked=checked+1;
   if checked>opt.max_scan_candidates,break;end
   probe=slproto.bccDecode(z(start+(1:114)),opt.polarity);
   count=sum(double(probe.word_bits(9:11)).*2.^(0:2)');
   if ~ismember(count,2:7) || start+114*count>numel(z),continue;end
   candidate=slproto.decodeGroup(z,start,count,opt);
   if candidate.accepted && candidate.fields.role_bit==1
       if isempty(second),second=candidate;else,second(end+1)=candidate;end %#ok<AGROW>
   end
end
h=struct('first',first,'second_unique',numel(second)==1,'second_candidates',second);
end
