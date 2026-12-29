// SPDX-License-Identifier: GPL-3.0-or-later
#include "m110d/appd_rx.h"
#include <cstdio>
#include <fstream>
#include <vector>
using namespace m110d;

static void field590(std::vector<cplx>& chips,const int* pn,int value,int n) {
    std::vector<int> d(n); for(int i=0;i<n;++i)d[i]=(value>>(2*(n-1-i)))&3;
    for(int c:walsh_section(pn,d.data(),n,true))chips.push_back(psk8(c));
}
static std::vector<double> tx590(const std::vector<int>& bits) {
    constexpr int sr=9600,sps=4;
    std::vector<cplx> chips;
    for(int count=19;count>=0;--count) {
        for(int c:walsh_section(kFixedPN,kFixedNine,9,true))chips.push_back(psk8(c));
        int cb=-1,wb=-1;
        for(int i=count;i<256;i+=32){int x=-1;if(count_from_bits(i,x)&&x==count){cb=i;break;}}
        for(int i=0;i<1024;++i){auto w=wid_from_bits(i);
            if(w.waveform==0&&w.interleaver==1&&w.constraint==7&&w.checksum_ok){wb=i;break;}}
        if(cb<0||wb<0)std::abort();
        field590(chips,kCountPN,cb,kCountSyms);field590(chips,kWidPN,wb,kWidSyms);
    }
    auto ip=interleaver_params(0,1);
    const ConvCode code=ConvCode::make(false);
    std::vector<int> payload=bits;
    for(int i=31;i>=0;--i)payload.push_back((kEOM>>i)&1);
    while(payload.size()%40)payload.push_back(0);
    for(size_t block=0;block<payload.size();block+=40) {
        int word[80]{};
        for(int j=0;j<40;++j){
            int h=0;for(int k=1;k<=6;++k)h|=payload[block+(j+6-k)%40]<<(k-1);
            int pair=code.out(h,payload[block+(j+6)%40]);
            word[(2*j*ip->increment)%80]=pair&1;
            word[((2*j+1)*ip->increment)%80]=(pair>>1)&1;
        }

        for(int i=0;i<40;++i)for(int j=0;j<32;++j)
            chips.push_back(psk8(walsh_scrambler()[(32*i+j)%kWalshScrLen]+walsh_chip(2*word[2*i]+word[2*i+1],i==39,j)));
    }
    auto taps=srrc_taps(sps,8,kRolloff);
    size_t lead=sr/5; std::vector<cplx> bb(2*lead+chips.size()*sps);
    for(size_t i=0;i<chips.size();++i)for(size_t j=0;j<taps.size();++j)
        bb[lead+i*sps-taps.size()/2+j]+=chips[i]*taps[j];
    std::vector<double> out(bb.size());
    double peak=0;
    for(size_t i=0;i<out.size();++i){out[i]=(bb[i]*std::polar(1.0,2*M_PI*kCarrierHz*(i%sr)/sr)).real();peak=std::max(peak,std::abs(out[i]));}
    for(auto& x:out)x*=.9/peak;
    return out;
}

int main(int argc,char**argv) {
  if(argc==4&&std::string(argv[1])=="tx") {
    std::ifstream f(argv[2]);std::string s;f>>s;std::vector<int> bits;
    for(char c:s){if(c!='0'&&c!='1')return 4;bits.push_back(c-'0');}
    auto x=tx590(bits);std::ofstream o(argv[3],std::ios::binary);
    o.write(reinterpret_cast<const char*>(x.data()),x.size()*sizeof(double));return !o;
  }

  if(argc!=2)return 2;
  std::ifstream f(argv[1],std::ios::binary|std::ios::ate);
  if(!f)return 3;
  auto n=f.tellg();
  if(n<=0||n%sizeof(double))return 4;
  std::vector<double> v(size_t(n)/sizeof(double));
  f.seekg(0); f.read(reinterpret_cast<char*>(v.data()),n);
  if(!f)return 5;
  auto r=AppDRx(RxOptions{}).run(v,9600);
  bool id=r.wid.waveform==0&&r.wid.interleaver==1&&r.wid.checksum_ok;
  std::printf("%d %d %d %ld %d ",r.acquired,id,r.eom,r.eom_bit,r.blocks_decoded);
  for(unsigned char b:r.bytes)std::printf("%02x",b);
  std::puts("");
}
