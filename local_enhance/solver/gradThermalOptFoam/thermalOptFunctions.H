/*---------------------------------------------------------------------------*\
    gradThermalOptFoam - helper functions

    * C1 cubic-Hermite material tables kappa(v), rho_cp(v) (values + exact
      derivatives written by optimizer/openfoam_backend.py for every composite
      model: Hasselman-Johnson, DEM, sample fit, LFA table, porosity)
    * multi-level smoothed Heaviside projection (identical to optimizer/projection.py)
    * Robin (convection + radiation) boundary handling through mixed patches
\*---------------------------------------------------------------------------*/

#ifndef thermalOptFunctions_H
#define thermalOptFunctions_H

#include "fvCFD.H"
#include "mixedFvPatchFields.H"

namespace Foam
{
namespace thermalOpt
{

static const scalar sigmaSB = 5.670374419e-8;

// ---------------------------------------------------------------- material
//  Piecewise cubic Hermite interpolant through (v_i, f_i, f'_i); linear
//  extrapolation beyond the end points.  eval() returns the interpolant and
//  its exact derivative, so the adjoint sensitivities are exact for the
//  property model the solver actually uses.
struct HermiteTable
{
    scalarList v;
    scalarList f;
    scalarList df;
    bool hasPureDiamond;
    scalar pureDiamond;
    bool binaryOnly;

    void read(const dictionary& d, const word& name)
    {
        v = scalarList(d.lookup("v"));
        f = scalarList(d.lookup("f"));
        df = scalarList(d.lookup("df"));
        hasPureDiamond = d.found("pureDiamond");
        pureDiamond = d.lookupOrDefault<scalar>("pureDiamond", 0.0);
        binaryOnly = d.lookupOrDefault<Switch>("binaryOnly", false);
        if (v.size() < 2 || f.size() != v.size() || df.size() != v.size())
        {
            FatalErrorInFunction
                << "table " << name << " needs >= 2 points and equal-length v, f, df"
                << exit(FatalError);
        }
        for (label i = 1; i < v.size(); ++i)
        {
            if (v[i] <= v[i-1])
            {
                FatalErrorInFunction
                    << "table " << name << ": v must be strictly increasing"
                    << exit(FatalError);
            }
        }
    }

    void eval(const scalar x, scalar& y, scalar& dy) const
    {
        if (hasPureDiamond && x == 1.0)
        {
            y = pureDiamond;
            dy = 0.0;
            return;
        }
        if (binaryOnly && x != 0.0)
        {
            FatalErrorInFunction << "Fixed pure-diamond recipes require 0 or 1, got "
                << x << exit(FatalError);
        }
        const label n = v.size();
        if (x <= v[0])
        {
            dy = df[0];
            y = f[0] + dy*(x - v[0]);
            return;
        }
        if (x >= v[n-1])
        {
            dy = df[n-1];
            y = f[n-1] + dy*(x - v[n-1]);
            return;
        }
        label lo = 0, hi = n - 1;
        while (hi - lo > 1)
        {
            const label mid = (lo + hi)/2;
            if (v[mid] <= x) lo = mid; else hi = mid;
        }
        const scalar h = v[hi] - v[lo];
        const scalar t = (x - v[lo])/h;
        const scalar t2 = t*t, t3 = t2*t;
        const scalar h00 = 2*t3 - 3*t2 + 1, h10 = t3 - 2*t2 + t;
        const scalar h01 = -2*t3 + 3*t2,    h11 = t3 - t2;
        y = h00*f[lo] + h10*h*df[lo] + h01*f[hi] + h11*h*df[hi];
        const scalar d00 = 6*t2 - 6*t, d10 = 3*t2 - 4*t + 1;
        const scalar d01 = -6*t2 + 6*t, d11 = 3*t2 - 2*t;
        dy = (d00*f[lo] + d01*f[hi])/h + d10*df[lo] + d11*df[hi];
    }
};


// -------------------------------------------------------------- projection
inline void project
(
    const scalar x,
    const scalar beta,
    const scalar eta,
    const scalarList& lv,
    scalar& y,
    scalar& dy
)
{
    const label n = lv.size();
    if (n == 1)
    {
        y = lv[0];
        dy = 0.0;
        return;
    }
    const scalar xc = min(max(x, lv[0]), lv[n-1]);
    label k = 0;
    while (k < n - 2 && xc >= lv[k+1])
    {
        ++k;
    }
    const scalar lo = lv[k];
    const scalar w = lv[k+1] - lo;
    const scalar s = (xc - lo)/w;
    const scalar den = Foam::tanh(beta*eta) + Foam::tanh(beta*(1.0 - eta));
    const scalar th = Foam::tanh(beta*(s - eta));
    y = lo + w*(Foam::tanh(beta*eta) + th)/den;
    dy = (x < lv[0] || x > lv[n-1]) ? 0.0 : beta*(1.0 - th*th)/den;
}


// ------------------------------------------------------------------ Robin
//  -kappa dT/dn = h (T_f - T_ref) + eps sigma (T_f^4 - T_amb^4)
//  linearised about the current face temperature and imposed through a mixed
//  patch:  T_f = f T_eff + (1 - f) T_P,  f = H/(H + kappa_P delta),
//  H = h + 4 eps sigma T_f^3.  At the Picard fixed point this is the exact
//  nonlinear balance.
inline void setPrimalRobin
(
    volScalarField& T,
    const volScalarField& kappa,
    const volScalarField& h,
    const volScalarField& Tr,
    const volScalarField& eps,
    const scalar TAmb
)
{
    const fvMesh& mesh = T.mesh();
    forAll(T.boundaryField(), patchi)
    {
        if (!isA<mixedFvPatchScalarField>(T.boundaryField()[patchi]))
        {
            FatalErrorInFunction
                << "patch " << mesh.boundary()[patchi].name()
                << " of field " << T.name() << " must be of type mixed"
                << exit(FatalError);
        }
        mixedFvPatchScalarField& Tp =
            refCast<mixedFvPatchScalarField>(T.boundaryFieldRef()[patchi]);

        const scalarField& hp = h.boundaryField()[patchi];
        const scalarField& Trp = Tr.boundaryField()[patchi];
        const scalarField es(sigmaSB*eps.boundaryField()[patchi]);
        const scalarField kP(kappa.boundaryField()[patchi].patchInternalField());
        const scalarField& dC = mesh.boundary()[patchi].deltaCoeffs();
        const scalarField Tf(Tp);

        const scalarField hr(4.0*es*pow3(Tf));
        const scalarField H(hp + hr);

        Tp.refValue() =
            (hp*Trp + hr*Tf - es*(pow4(Tf) - pow4(TAmb)))/max(H, VSMALL);
        Tp.refGrad() = 0.0;
        Tp.valueFraction() = H/(H + kP*dC);
    }
}


//  adjoint: -kappa dlambda/dn = (h + 4 eps sigma T_f^3) lambda
inline void setAdjointRobin
(
    volScalarField& lambda,
    const volScalarField& T,
    const volScalarField& kappa,
    const volScalarField& h,
    const volScalarField& eps
)
{
    const fvMesh& mesh = T.mesh();
    forAll(lambda.boundaryField(), patchi)
    {
        if (!isA<mixedFvPatchScalarField>(lambda.boundaryField()[patchi]))
        {
            FatalErrorInFunction
                << "patch " << mesh.boundary()[patchi].name()
                << " of field " << lambda.name() << " must be of type mixed"
                << exit(FatalError);
        }
        mixedFvPatchScalarField& lp =
            refCast<mixedFvPatchScalarField>(lambda.boundaryFieldRef()[patchi]);

        const scalarField& hp = h.boundaryField()[patchi];
        const scalarField es(sigmaSB*eps.boundaryField()[patchi]);
        const scalarField kP(kappa.boundaryField()[patchi].patchInternalField());
        const scalarField& dC = mesh.boundary()[patchi].deltaCoeffs();
        const scalarField& Tf = T.boundaryField()[patchi];

        const scalarField H(hp + 4.0*es*pow3(Tf));

        lp.refValue() = 0.0;
        lp.refGrad() = 0.0;
        lp.valueFraction() = H/(H + kP*dC);
    }
}

} // End namespace thermalOpt
} // End namespace Foam

#endif
