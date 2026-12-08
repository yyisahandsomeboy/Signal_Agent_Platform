function archive_front
% Read only observed soft frequency grids from the published UT MAT archive.
root=getenv('IQ_ROOT'); out=getenv('IQ_WORK'); input=getenv('IQ_MAT');
addpath(fullfile(root,'upstream','matlab','baseline'),fullfile(root,'upstream','matlab','protocol_receiver'));
a=author_sequences(fullfile(root,'upstream')); c=slproto.coordinates();
opt=slproto.defaultOptions(); opt.scan_second_header=false;
pn=slproto.pnReference('utexas_verified_pairclock'); maxNumCompThreads(2);
d=h5info(input,'/yDataSoft');dims=d.Dataspace.Size;
assert(numel(dims)==3 && isequal(dims(1:2),[1024 301]),'Expected 1024x301 soft grids');
limit=str2double(getenv('IQ_LIMIT')); total=min(dims(3),limit);
fprintf('ARCHIVE_TOTAL %d %d\n',total,dims(3));
block=8; if ~isempty(d.ChunkSize),block=max(1,min(13,d.ChunkSize(3)));end
for first=0:block:total-1
    n=min(block,total-first);buf=[];
    for j=0:n-1
        idx=first+j;fid=sprintf('A%04d',idx); work=fullfile(out,'frames',fid);
        file=fullfile(work,'frontend.json');
        if ~isfile(file)
            if isempty(buf)
                data=h5read(input,'/yDataSoft',[1 1 first+1],[1024 301 n]);
                if isstruct(data),buf=complex(data.real,data.imag);else,buf=data;end
                clear data
            end
            if ~isfolder(work),mkdir(work);end
            grid=buf(:,:,j+1);
            [original,fit]=slproto.calibrateGrid(double(grid),a.pilots);
            rot=original.*conj(pn);z=reshape(rot(c.payload_rows,2:301),[],1);
            h=slproto.findHeaders(z,opt);
            if h.first.accepted && ~h.second_unique
                scan=opt;scan.scan_second_header=true;h=slproto.findHeaders(z,scan);
            end
            measured=struct('frame_id',fid,'archive_frame0',idx,'pn_model','utexas_verified_pairclock', ...
              'first',thin(h.first),'second',[],'soft_ref','grid.cf32','receiver',struct('pilot_evm',fit.heldout_pilot_evm));
            if h.second_unique,measured.second=thin(h.second_candidates);end
            try
                gain=slproto.resourceCalibration(original,a.pilots);
                z=z./repelem(gain.gain_per_column(:),numel(c.payload_rows));
                measured.receiver.pilot_gain_applied=true;
            catch ME
                measured.receiver.pilot_gain_applied=false;
                measured.receiver.pilot_gain_diagnostic=ME.identifier;
            end
            soft=fullfile(work,'grid.cf32');f=fopen([soft '.part'],'w','ieee-le');assert(f>=0);
            fwrite(f,[real(z).';imag(z).'],'single');fclose(f);movefile([soft '.part'],soft,'f');
            item=struct('input_layer','observed_frequency_grid','archive_frame0',idx,'frames',{{measured}});
            f=fopen([file '.part'],'w');fwrite(f,jsonencode(item),'char');fclose(f);movefile([file '.part'],file,'f');
        end
        fprintf('ARCHIVE_FRAME %d\n',idx);
    end
end
end

function h=thin(h)
h=rmfield(h,{'blocks','word_bits'});
end
