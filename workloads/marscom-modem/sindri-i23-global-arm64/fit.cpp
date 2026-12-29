// Streaming QR on equal windows. Input consists of three equal-length PCM16 arrays.
#include <array>
#include <cmath>
#include <cstdio>
#include <vector>
#include <cstdint>
#include <algorithm>

int main(){
    constexpr int p=49;
    using Row=std::array<double,p+1>;
    std::vector<int16_t> data;
    int16_t sample;
    while(std::fread(&sample,2,1,stdin)==1) data.push_back(sample);
    if(std::ferror(stdin)||data.size()%3||data.size()<600||data.size()>3000000) return 1;
    int n=data.size()/3;
    auto y=data.data(), x=y+n, z=x+n;
    Row R[p]{};
    std::vector<int> test;
    for(int t=0;t<=n-p;++t){
        if(!std::equal(x+t,x+t+p,z+t)){test.push_back(t);continue;}
        Row row{};
        std::copy_n(x+t,p,row.begin());
        row[p]=y[t+24];
        for(int j=0;j<p;++j){
            if(row[j]==0) continue;
            auto& r=R[j];
            double h=std::hypot(r[j],row[j]), c=r[j]/h, s=row[j]/h;
            for(int k=j;k<=p;++k){
                double a=r[k], b=row[k];
                r[k]=c*a+s*b;
                row[k]=c*b-s*a;
            }
        }
    }
    if(test.empty()) return 2;
    Row w{};
    for(int i=p-1;i>=0;--i){
        double v=R[i][p];
        for(int j=i+1;j<p;++j) v-=w[j]*R[i][j];
        if(!(R[i][i]>1e-6)) return 3;
        w[i]=v/R[i][i];
    }
    // Export orthogonal SSE and independent difference expansion per segment.
    double out[8][4]{};
    for(int t:test){
        double a=y[t+24], b=a;
        for(int i=0;i<p;++i){
            a-=w[i]*x[t+i];
            b-=w[i]*z[t+i];
        }
        auto& d=out[t*8/n];
        d[0]+=a*a; d[1]+=b*b; d[2]+=2*a*(a-b); d[3]+=(a-b)*(a-b);
    }
    std::printf("%zu\n",test.size());
    for(auto& row:out) std::printf("%.17g %.17g %.17g %.17g\n",row[0],row[1],row[2],row[3]);
}
