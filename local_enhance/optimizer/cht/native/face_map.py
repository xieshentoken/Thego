"""Build a job-local v2512 mapping specialization from the installed GPL source.

No modification to the OpenFOAM installation. Keep the original function body as
fallback for every non-conformal interface and unknown source revision.
"""
import hashlib
from pathlib import Path
import sys

SUPPORTED = "05295df0afef1c14041363d3aa2c4672a15a193958b0962280244c55abe94069"

SHORTCUT = r"""
    if (mode_ == NEARESTPATCHFACE && sameWorld() && sampleRegion() != patch_.boundaryMesh().mesh().name())
    {
        const polyPatch& src = lookupPatch(sampleRegion(), samplePatch());
        using Vertex = std::array<scalar,3>;
        using Tri = std::array<Vertex,3>;
        const auto key = [](const polyPatch& p, const label i)
        {
            Tri t;
            const pointField& xyz = p.points();
            for (label k=0; k<3; ++k)
            {
                const point& v = xyz[p[i][k]];
                t[k] = Vertex{{v.x(),v.y(),v.z()}};
            }
            std::sort(t.begin(),t.end());
            return t;
        };
        bool exact = src.size() == patch_.size();
        std::map<Tri,label> index;
        labelList send(patch_.size()), receive(patch_.size());
        for (label i=0; exact && i<src.size(); ++i)
        {
            exact = src[i].size()==3 && index.emplace(key(src,i),i).second;
        }
        for (label i=0; exact && i<patch_.size(); ++i)
        {
            if (patch_[i].size()!=3 || magSqr(offsettedPoints[i]-patchPoints()[i])!=0)
            {
                exact=false;
                break;
            }
            const auto it = index.find(key(patch_,i));
            if (it==index.end())
            {
                exact=false;
                break;
            }
            send[i]=it->second;
            receive[i]=i;
            index.erase(it);
        }
        reduce(exact, andOp<bool>(), Pstream::msgType(), myComm);
        if (exact)
        {
            const label rank = Pstream::myProcNo(myComm);
            mapPtr_.reset(new mapDistribute(myComm));
            mapPtr_().subMap().setSize(Pstream::nProcs(myComm));
            mapPtr_().constructMap().setSize(Pstream::nProcs(myComm));
            mapPtr_().subMap()[rank].transfer(send);
            mapPtr_().constructMap()[rank].transfer(receive);
            mapPtr_().constructSize() = patch_.size();
            updateMeshTime().setUpToDate();
            updateSampleMeshTime().setUpToDate();
            Info<< "Thego exact triangle map " << patch_.name() << endl;
            return;
        }
    }
"""


def generate(source, target):
    if not source.is_file():
        print("No v2512 mapping source, retaining native patch search.")
        return False
    data = source.read_bytes()
    if hashlib.sha256(data).hexdigest() != SUPPORTED:
        print("Unrecognised OpenCFD source, retaining native patch search.")
        return False
    text = data.decode()
    start = text.index("void Foam::mappedPatchBase::calcMapping() const")
    body = text[start:text.index("\n}\n", start)+3]
    marker = "    // Do a sanity check"
    if body.count(marker) != 1:
        raise ValueError("Unexpected mappedPatchBase implementation.")
    prefix = text[:text.index('#include "addToRunTimeSelectionTable.H"')]
    includes = '#include "mapDistribute.H"\n#include "polyMesh.H"\n#include "polyPatch.H"\n#include "OFstream.H"\n#include "meshTools.H"\n#include <algorithm>\n#include <map>\n#include <array>\n'
    target.write_text(prefix + includes + body.replace(marker, SHORTCUT + marker))
    return True


if __name__ == "__main__":
    generate(Path(sys.argv[1]), Path("ThegoMapping.C"))
