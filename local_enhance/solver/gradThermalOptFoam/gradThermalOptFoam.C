/*---------------------------------------------------------------------------*\
  =========                 |
  \\      /  F ield         | gradThermalOptFoam  (thermal-conductivity
   \\    /   O peration     | optimisation workbench, v0.04)
    \\  /    A nd           |
     \\/     M anipulation  |
-------------------------------------------------------------------------------
Application
    gradThermalOptFoam

Description
    Steady or transient (Backward Euler) conduction with a spatially varying,
    design-dependent conductivity kappa(v_d) and heat capacity rho_cp(v_d)
    (Diamond/Cu composite, tabulated by the Python side), frozen exterior
    convection h(x), T_ref(x) and nonlinear radiation, plus the discrete
    adjoint of a KS-aggregated chip temperature.  One call = one optimisation
    function/gradient evaluation (Steps A-C of the workbench):

      A  Helmholtz PDE filter   -r^2 lap(vf) + vf = vd     (heat-sink cells)
         multi-level projection vp = P(vf),  kappa = kappa(vp), C = rho_cp(vp)
      B  primal  -div(kappa grad T) = q'''   + Robin/radiation (mixed patches)
         transient: C (T^n - T^n-1)/dt - div(kappa grad T^n) = s_n q''',
         space-time KS over chip cells and steps (weights dt/tau)
      C  adjoint -div(kappa grad lambda) = dT_KS/dT on the chip
         transient: reverse sweep over the steps, incl. the capacity term
         exact discrete sensitivities dT_KS/dvd and dV_dia/dvd, chained back
         through projection and filter (self-adjoint Helmholtz operator)

    Inputs  (time 0):  vd, qVol, hExt, TrefExt, epsExt, T, lambda
                       system/optimizationDict
    Outputs (time 1):  T (transient: at the peak step), T_end, lambda,
                       kappa, vdFilt, vdPhys, dTKSdvd, dVdvd
                       optResults.dat  (T_KS, T_max, V_dia, t_peak, energy_stored)
                       transientTrace.dat (t, power scale, T_max, T_KS, Q_out)

    Face conductivity: series resistance (distance-weighted harmonic mean),
    kappa_f = 1/((1-w)/kappa_P + w/kappa_N).  The discretisation is identical
    to optimizer/fv_backend.py, which serves as a cell-by-cell reference.

Usage
    gradThermalOptFoam [-writeMeshInfo] [-case dir]

    -writeMeshInfo  write meshInfo/cells.dat and meshInfo/patch_<name>.dat
                    (centres, volumes, zone ids, face normals/areas) and exit.

    Tested API subset is common to OpenFOAM.com (v2006+) and OpenFOAM.org
    (v9+); see README for notes.
\*---------------------------------------------------------------------------*/

#include "fvCFD.H"
#include "zeroGradientFvPatchFields.H"
#include "mixedFvPatchFields.H"
#include "OFstream.H"
#include <cmath>
#include "thermalOptFunctions.H"

#if defined(OPENFOAM) && (OPENFOAM >= 1712)
    #define GTO_FOAM_COM 1
#endif

using namespace Foam::thermalOpt;

static bool hasOption(const Foam::argList& args, const Foam::word& opt)
{
#ifdef GTO_FOAM_COM
    return args.found(opt);
#else
    return args.optionFound(opt);
#endif
}

// * * * * * * * * * * * * * * * * * * * * * * * * * * * * * * * * * * * * * //

int main(int argc, char *argv[])
{
    argList::addNote
    (
        "Conduction + adjoint + sensitivities for Diamond/Cu conductivity"
        " topology optimisation (one evaluation per call)."
    );
    argList::addBoolOption
    (
        "writeMeshInfo",
        "write cell / boundary-face geometry to meshInfo/ and exit"
    );

    #include "setRootCase.H"
    #include "createTime.H"
    #include "createMesh.H"

    // ------------------------------------------------------------- zones
    const label chipZ = mesh.cellZones().findZoneID("chip");
    const label timZ = mesh.cellZones().findZoneID("tim1");
    const label hsZ = mesh.cellZones().findZoneID("heatsink");
    if (chipZ < 0 || hsZ < 0)
    {
        FatalErrorInFunction
            << "cellZones 'chip' and 'heatsink' are required (tim1 optional)"
            << exit(FatalError);
    }
    labelList zoneId(mesh.nCells(), 0);
    forAll(mesh.cellZones()[chipZ], i) { zoneId[mesh.cellZones()[chipZ][i]] = 1; }
    if (timZ >= 0)
    {
        forAll(mesh.cellZones()[timZ], i) { zoneId[mesh.cellZones()[timZ][i]] = 2; }
    }
    forAll(mesh.cellZones()[hsZ], i) { zoneId[mesh.cellZones()[hsZ][i]] = 3; }
    forAll(zoneId, celli)
    {
        if (zoneId[celli] == 0)
        {
            FatalErrorInFunction
                << "cell " << celli << " belongs to no zone" << exit(FatalError);
        }
    }

    if (hasOption(args, "writeMeshInfo"))
    {
        #include "writeMeshInfo.H"
        Info<< "End (mesh info written)" << endl;
        return 0;
    }

    #include "readOptimizationDict.H"
    #include "createFields.H"

    const scalarField& V = mesh.V();
    const labelUList& own = mesh.owner();
    const labelUList& nei = mesh.neighbour();
    const surfaceScalarField& weights = mesh.weights();
    const surfaceScalarField& magSf = mesh.magSf();
    const surfaceScalarField& deltaC = mesh.nonOrthDeltaCoeffs();

    // Helmholtz filter diffusivity r^2 on heat-sink/heat-sink faces only
    // (zero flux across the heat-sink boundary; other cells decouple).
    surfaceScalarField r2f
    (
        IOobject("r2f", runTime.timeName(), mesh, IOobject::NO_READ, IOobject::NO_WRITE),
        mesh,
        dimensionedScalar("r2f", dimArea, 0.0)
    );
    forAll(nei, facei)
    {
        if (zoneId[own[facei]] == 3 && zoneId[nei[facei]] == 3)
        {
            r2f[facei] = sqr(filterRadius);
        }
    }
    const dimensionedScalar one("one", dimless, 1.0);

    // Output goes to time 1
    runTime++;
    Info<< "Writing results to time " << runTime.timeName() << nl << endl;

    // ================================================= Step A: filter
    scalar vdMin = GREAT, vdMax = -GREAT;
    forAll(zoneId, celli)
    {
        if (zoneId[celli] == 3)
        {
            if (separateCompositeLimit && !(vd[celli] >= 0 && (vd[celli] <= compositeMax ||
                                                (vMax == 1 && vd[celli] == 1))))
            {
                FatalErrorInFunction << "Raw fraction in cell " << celli
                    << " is outside the composite and insert settings" << exit(FatalError);
            }
            vdMin = min(vdMin, vd[celli]);
            vdMax = max(vdMax, vd[celli]);
        }
    }
    reduce(vdMin, minOp<scalar>());
    reduce(vdMax, maxOp<scalar>());
    // An assigned insert is a discrete material. Blending it with neighbouring
    // composite cells would produce loading in the forbidden interval.
    const bool hasInserts = separateCompositeLimit && vdMax == 1;
    const bool useFilter = applyFilter && filterRadius > 0.0 && !hasInserts;
    // A constant design solves the no-flux Helmholtz equation exactly.
    const bool filterMixedDesign = useFilter && vdMin != vdMax;
    if (filterMixedDesign)
    {
        fvScalarMatrix fEqn
        (
            fvm::Sp(one, vdFilt) - fvm::laplacian(r2f, vdFilt) == vd
        );
        fEqn.solve();
    }
    else
    {
        vdFilt.primitiveFieldRef() = vd.primitiveField();
        vdFilt.correctBoundaryConditions();
    }

    // projection + kappa (tabulated composite model, see optimizer/openfoam_backend.py)
    scalarField dProj(mesh.nCells(), 1.0);
    scalarField dKdv(mesh.nCells(), 0.0);
    scalarField Ccell(mesh.nCells(), 0.0);   // volumetric heat capacity rho*cp
    scalarField dCdv(mesh.nCells(), 0.0);
    forAll(zoneId, celli)
    {
        if (zoneId[celli] == 3)
        {
            if (separateCompositeLimit && filterMixedDesign)
            {
                vdFilt[celli] = max(vdMin, min(vdMax, vdFilt[celli]));
            }
            else if (vMax == 1.0 && filterMixedDesign)
            {
                // The connected heatsink's filtered field is strictly interior.
                vdFilt[celli] = max(vdMin, min(vdFilt[celli], min(vdMax, std::nextafter(scalar(1), scalar(0)))));
            }
            if (projActive && !hasInserts)
            {
                scalar y, dy;
                project(vdFilt[celli], projBeta, projEta, projLevels, y, dy);
                if (projLevels.size() > 1 && vMax == 1.0 && projLevels.last() == 1.0)
                {
                    y = vdFilt[celli] == 1.0 ? 1.0 : min(y, std::nextafter(scalar(1), scalar(0)));
                }
                vdPhys[celli] = y;
                dProj[celli] = dy;
            }
            else
            {
                vdPhys[celli] = vdFilt[celli];
            }
            scalar k, dk, c, dc;
            if (separateCompositeLimit && !(vdPhys[celli] >= 0 && (vdPhys[celli] <= compositeMax ||
                                                   (hasInserts && vdPhys[celli] == 1))))
            {
                FatalErrorInFunction << "Projected fraction in cell " << celli
                    << " is outside the composite and insert settings" << exit(FatalError);
            }
            kappaTab.eval(vdPhys[celli], k, dk);
            capTab.eval(vdPhys[celli], c, dc);
            kappa[celli] = k;
            dKdv[celli] = dk;
            Ccell[celli] = c;
            dCdv[celli] = dc;
        }
        else
        {
            vdPhys[celli] = 0.0;
            kappa[celli] = (zoneId[celli] == 1) ? kChip : kTim;
            Ccell[celli] = (zoneId[celli] == 1) ? rhoCpChip : rhoCpTim;
        }
    }
    if (vdMin < -SMALL || vdMax > vMax + SMALL)
    {
        WarningInFunction
            << "design field vd outside [0, vMax]: min " << vdMin
            << " max " << vdMax << endl;
    }
    vdPhys.correctBoundaryConditions();
    kappa.correctBoundaryConditions();

    // face conductivity: series resistance between cell centres
    forAll(nei, facei)
    {
        const scalar w = weights[facei];
        kappaf[facei] =
            1.0/((1.0 - w)/kappa[own[facei]] + w/kappa[nei[facei]]);
    }
    forAll(kappaf.boundaryField(), patchi)
    {
        kappaf.boundaryFieldRef()[patchi] = kappa.boundaryField()[patchi];
    }

    scalar Vdia = 0.0, Vchip = 0.0;
    forAll(zoneId, celli)
    {
        if (zoneId[celli] == 3) Vdia += V[celli]*vdPhys[celli];
        if (zoneId[celli] == 1) Vchip += V[celli];
    }
    reduce(Vdia, sumOp<scalar>());
    reduce(Vchip, sumOp<scalar>());

    // ------------------------------------------------ shared building blocks
    label nlIter = 0;

    // steady Picard/Robin solve:  -div(kappa grad T) = scale q
    auto solveSteady = [&](const scalar scale)
    {
        scalar maxDT = GREAT;
        for (nlIter = 1; nlIter <= maxNonlinearIter; ++nlIter)
        {
            setPrimalRobin(T, kappa, hExt, TrefExt, epsExt, TAmb);
            const scalarField Told(T.primitiveField());
            fvScalarMatrix TEqn(-fvm::laplacian(kappaf, T) == scale*qVol);
            TEqn.solve();
            maxDT = gMax(mag(T.primitiveField() - Told)());
            if (maxDT < nonlinearTol) return;
        }
        FatalErrorInFunction
            << "steady Robin/radiation iteration not converged: max|dT| = "
            << maxDT << " K" << exit(FatalError);
    };

    // dJ/dkappa_i += -lam^T dR/dkappa_i at the state Tn (faces + Robin faces)
    auto accumulateDJdk = [&]
    (
        const volScalarField& Tn,
        const volScalarField& lam,
        scalarField& dJdk
    )
    {
        forAll(nei, facei)
        {
            const label P = own[facei];
            const label N = nei[facei];
            const scalar w = weights[facei];
            const scalar g = magSf[facei]*deltaC[facei]*sqr(kappaf[facei]);
            const scalar prod = (Tn[P] - Tn[N])*(lam[P] - lam[N]);
            dJdk[P] -= g*(1.0 - w)/sqr(kappa[P])*prod;
            dJdk[N] -= g*w/sqr(kappa[N])*prod;
        }
        forAll(Tn.boundaryField(), patchi)
        {
            const fvPatch& p = mesh.boundary()[patchi];
            const labelUList& fc = p.faceCells();
            const scalarField& Tf = Tn.boundaryField()[patchi];
            const scalarField& hp = hExt.boundaryField()[patchi];
            const scalarField& ep = epsExt.boundaryField()[patchi];
            const scalarField& dC = p.deltaCoeffs();
            const scalarField& mS = p.magSf();
            forAll(fc, i)
            {
                const label c = fc[i];
                const scalar H = hp[i] + 4.0*sigmaSB*ep[i]*pow3(Tf[i]);
                const scalar dqdk =
                    H*(Tn[c] - Tf[i])*dC[i]/(H + kappa[c]*dC[i]);
                dJdk[c] -= mS[i]*dqdk*lam[c];
            }
        }
    };

    // heat leaving through the Robin faces (W) at the state Tn
    auto boundaryLoss = [&](const volScalarField& Tn)
    {
        scalar Q = 0.0;
        forAll(Tn.boundaryField(), patchi)
        {
            const fvPatch& p = mesh.boundary()[patchi];
            const labelUList& fc = p.faceCells();
            const scalarField& Tf = Tn.boundaryField()[patchi];
            const scalarField& dC = p.deltaCoeffs();
            const scalarField& mS = p.magSf();
            forAll(fc, i)
            {
                Q += mS[i]*kappa[fc[i]]*dC[i]*(Tn[fc[i]] - Tf[i]);
            }
        }
        reduce(Q, sumOp<scalar>());
        return Q;
    };

    scalar TKS = 0.0, TmaxOut = 0.0, tPeak = 0.0, energyStored = 0.0;
    scalarField dJdk(mesh.nCells(), 0.0);
    scalarField dJdvCap(mesh.nCells(), 0.0);

    if (!transient)
    {
        // ============================================= Step B: steady primal
        solveSteady(1.0);

        scalar TrefKS = -GREAT;
        forAll(zoneId, celli)
        {
            if (zoneId[celli] == 1) TrefKS = max(TrefKS, T[celli]);
        }
        reduce(TrefKS, maxOp<scalar>());
        scalar S = 0.0;
        forAll(zoneId, celli)
        {
            if (zoneId[celli] == 1)
            {
                S += (ksSum ? 1.0 : V[celli])*Foam::exp(ksBeta*(T[celli] - TrefKS));
            }
        }
        reduce(S, sumOp<scalar>());
        TKS = TrefKS + Foam::log(ksSum ? S : S/Vchip)/ksBeta;
        TmaxOut = TrefKS;

        // ============================================= Step C: steady adjoint
        if (computeAdjoint)
        {
            forAll(zoneId, celli)
            {
                ksSrc[celli] = (zoneId[celli] == 1)
                    ? Foam::exp(ksBeta*(T[celli] - TrefKS))/S/(ksSum ? V[celli] : 1.0)
                    : 0.0;
            }
            setAdjointRobin(lambda, T, kappa, hExt, epsExt);
            fvScalarMatrix lEqn(-fvm::laplacian(kappaf, lambda) == ksSrc);
            lEqn.solve();
            accumulateDJdk(T, lambda, dJdk);
        }
    }
    else
    {
        // ============================================= Step B: transient primal (Backward Euler)
        const label nSteps = times.size() - 1;
        if (nSteps < 1 || powerScale.size() != nSteps)
        {
            FatalErrorInFunction
                << "transient needs times (N+1) and powerScale (N)" << exit(FatalError);
        }
        boolList inWindow(nSteps + 1, false);
        scalar tWindow = 0.0;
        for (label n = 1; n <= nSteps; ++n)
        {
            inWindow[n] = times[n] >= ksWindowStart - 1e-15;
            if (inWindow[n]) tWindow += times[n] - times[n-1];
        }
        if (!(tWindow > 0.0))
        {
            FatalErrorInFunction
                << "the KS time window contains no time step" << exit(FatalError);
        }
        T.primitiveFieldRef() = TInit;
        setPrimalRobin(T, kappa, hExt, TrefExt, epsExt, TAmb);
        T.correctBoundaryConditions();
        if (steadyStart)
        {
            solveSteady(baselineScale);
        }

        PtrList<volScalarField> Thist(nSteps + 1);
        Thist.set(0, new volScalarField(IOobject("Thist0", runTime.timeName(), mesh), T));
        scalarField Qout(nSteps, 0.0), TmaxTrace(nSteps, 0.0), TksTrace(nSteps, 0.0);

        for (label n = 1; n <= nSteps; ++n)
        {
            const scalar dt = times[n] - times[n-1];
            forAll(Cdt, celli) { Cdt[celli] = Ccell[celli]/dt; }
            volScalarField TstepOld("TstepOld", T);
            scalar maxDT = GREAT;
            for (nlIter = 1; nlIter <= maxNonlinearIter; ++nlIter)
            {
                setPrimalRobin(T, kappa, hExt, TrefExt, epsExt, TAmb);
                const scalarField Tit(T.primitiveField());
                fvScalarMatrix TEqn
                (
                    fvm::Sp(Cdt, T) - fvm::laplacian(kappaf, T)
                 == powerScale[n-1]*qVol + Cdt*TstepOld
                );
                TEqn.solve();
                maxDT = gMax(mag(T.primitiveField() - Tit)());
                if (maxDT < nonlinearTol) break;
            }
            if (maxDT >= nonlinearTol)
            {
                FatalErrorInFunction
                    << "transient step " << n << " not converged" << exit(FatalError);
            }
            Thist.set(n, new volScalarField(IOobject(word("Thist" + Foam::name(n)), runTime.timeName(), mesh), T));
            Qout[n-1] = boundaryLoss(T);
            scalar tm = -GREAT, s1 = 0.0;
            forAll(zoneId, celli) { if (zoneId[celli] == 1) tm = max(tm, T[celli]); }
            reduce(tm, maxOp<scalar>());
            forAll(zoneId, celli)
            {
                if (zoneId[celli] == 1)
                {
                    s1 += (ksSum ? 1.0 : V[celli])*Foam::exp(ksBeta*(T[celli] - tm));
                }
            }
            reduce(s1, sumOp<scalar>());
            TmaxTrace[n-1] = tm;
            TksTrace[n-1] = tm + Foam::log(ksSum ? s1 : s1/Vchip)/ksBeta;
            Info<< "step " << n << "  t = " << times[n] << "  T_max = " << tm << endl;
        }

        // space-time KS with weights dt_n/tau (sum) or V_j dt_n/(V_chip t_window) (mean)
        scalar TrefKS = -GREAT;
        label nPeak = 1;
        for (label n = 1; n <= nSteps; ++n)
        {
            if (!inWindow[n]) continue;
            if (TmaxTrace[n-1] > TrefKS) { TrefKS = TmaxTrace[n-1]; nPeak = n; }
        }
        scalar S = 0.0;
        for (label n = 1; n <= nSteps; ++n)
        {
            if (!inWindow[n]) continue;
            const scalar dt = times[n] - times[n-1];
            const scalar wn = ksSum ? dt/ksTimeScale : dt;
            const volScalarField& Tn = Thist[n];
            forAll(zoneId, celli)
            {
                if (zoneId[celli] == 1)
                {
                    S += wn*(ksSum ? 1.0 : V[celli])*Foam::exp(ksBeta*(Tn[celli] - TrefKS));
                }
            }
        }
        reduce(S, sumOp<scalar>());
        TKS = TrefKS + Foam::log(ksSum ? S : S/(Vchip*tWindow))/ksBeta;
        TmaxOut = TrefKS;
        tPeak = times[nPeak];
        forAll(Ccell, celli)
        {
            energyStored += V[celli]*Ccell[celli]*(Thist[nSteps][celli] - Thist[0][celli]);
        }
        reduce(energyStored, sumOp<scalar>());

        if (Pstream::master())
        {
            OFstream os(runTime.path()/"transientTrace.dat");
            os.precision(16);
            os  << "# t  powerScale  T_max  T_KS  Q_out" << nl;
            for (label n = 1; n <= nSteps; ++n)
            {
                os  << times[n] << ' ' << powerScale[n-1] << ' ' << TmaxTrace[n-1]
                    << ' ' << TksTrace[n-1] << ' ' << Qout[n-1] << nl;
            }
        }

        // ============================================= Step C: reverse sweep
        if (computeAdjoint)
        {
            volScalarField lamNext("lamNext", lambda);
            lamNext.primitiveFieldRef() = 0.0;
            for (label n = nSteps; n >= 1; --n)
            {
                const scalar dt = times[n] - times[n-1];
                const scalar wn = ksSum ? dt/ksTimeScale : dt;
                const volScalarField& Tn = Thist[n];
                forAll(zoneId, celli)
                {
                    ksSrc[celli] = (inWindow[n] && zoneId[celli] == 1)
                        ? wn*Foam::exp(ksBeta*(Tn[celli] - TrefKS))/S/(ksSum ? V[celli] : 1.0)
                        : 0.0;
                    if (n < nSteps)
                    {
                        // + C/dt_{n+1} lam^{n+1}  (per volume)
                        ksSrc[celli] += Ccell[celli]/(times[n+1] - times[n])*lamNext[celli];
                    }
                    Cdt[celli] = Ccell[celli]/dt;
                }
                setAdjointRobin(lambda, Tn, kappa, hExt, epsExt);
                fvScalarMatrix lEqn(fvm::Sp(Cdt, lambda) - fvm::laplacian(kappaf, lambda) == ksSrc);
                lEqn.solve();
                accumulateDJdk(Tn, lambda, dJdk);
                const volScalarField& Tp = Thist[n-1];
                forAll(zoneId, celli)
                {
                    if (zoneId[celli] == 3)
                    {
                        dJdvCap[celli] -= lambda[celli]*V[celli]*dCdv[celli]*(Tn[celli] - Tp[celli])/dt;
                    }
                }
                lamNext.primitiveFieldRef() = lambda.primitiveField();
            }
            if (steadyStart)
            {
                // T^0 solves the steady baseline: J0^T lam0 = C/dt_1 lam^1
                const scalar dt1 = times[1] - times[0];
                forAll(zoneId, celli)
                {
                    ksSrc[celli] = Ccell[celli]/dt1*lamNext[celli];
                }
                setAdjointRobin(lambda, Thist[0], kappa, hExt, epsExt);
                fvScalarMatrix l0(-fvm::laplacian(kappaf, lambda) == ksSrc);
                l0.solve();
                accumulateDJdk(Thist[0], lambda, dJdk);
                lambda.primitiveFieldRef() = lamNext.primitiveField();
            }
            else
            {
                lambda.primitiveFieldRef() = lamNext.primitiveField();
            }
            lambda.correctBoundaryConditions();
        }

        // outputs: T at the peak step, T at the end
        T.primitiveFieldRef() = Thist[nPeak].primitiveField();
        T.correctBoundaryConditions();
        Tend.primitiveFieldRef() = Thist[nSteps].primitiveField();
        Tend.correctBoundaryConditions();
        Tend.write();
    }

    Info<< nl << "T_KS = " << TKS << " K, T_max(chip) = " << TmaxOut
        << " K, V_dia = " << Vdia << " m^3" << nl << endl;

    if (computeAdjoint)
    {
        // chain to the filtered field: dJ/dvf = (dJ/dkappa dkappa/dvp + dJ/dC dC/dvp) dP/dvf
        forAll(zoneId, celli)
        {
            if (zoneId[celli] == 3)
            {
                sensSrcT[celli] =
                    (dJdk[celli]*dKdv[celli] + dJdvCap[celli])*dProj[celli]/V[celli];
                sensSrcV[celli] = dProj[celli];      // V_i dP/dvf / V_i
            }
            else
            {
                sensSrcT[celli] = 0.0;
                sensSrcV[celli] = 0.0;
            }
        }

        // back through the Helmholtz filter: dJ/dvd = V A^-1 dJ/dvf
        if (useFilter)
        {
            {
                fvScalarMatrix sEqn
                (
                    fvm::Sp(one, sensFilt) - fvm::laplacian(r2f, sensFilt) == sensSrcT
                );
                sEqn.solve();
                dTKSdvd.primitiveFieldRef() = sensFilt.primitiveField()*V;
            }
            {
                sensFilt.primitiveFieldRef() = 0.0;
                fvScalarMatrix sEqn
                (
                    fvm::Sp(one, sensFilt) - fvm::laplacian(r2f, sensFilt) == sensSrcV
                );
                sEqn.solve();
                dVdvd.primitiveFieldRef() = sensFilt.primitiveField()*V;
            }
        }
        else
        {
            dTKSdvd.primitiveFieldRef() = sensSrcT.primitiveField()*V;
            dVdvd.primitiveFieldRef() = sensSrcV.primitiveField()*V;
        }
        dTKSdvd.correctBoundaryConditions();
        dVdvd.correctBoundaryConditions();

        lambda.write();
        dTKSdvd.write();
        dVdvd.write();
    }

    T.write();
    kappa.write();
    vdFilt.write();
    vdPhys.write();

    if (Pstream::master())
    {
        OFstream os(runTime.path()/"optResults.dat");
        os.precision(16);
        os  << "pureDiamondEndpoint " << label(kappaTab.hasPureDiamond && capTab.hasPureDiamond) << nl
            << "separateCompositeLimit " << label(separateCompositeLimit) << nl
            << "T_KS " << TKS << nl
            << "T_max " << TmaxOut << nl
            << "V_dia " << Vdia << nl
            << "t_peak " << tPeak << nl
            << "energy_stored " << energyStored << nl
            << "nonlinearIterations " << nlIter << nl;
    }

    Info<< "ExecutionTime = " << runTime.elapsedCpuTime() << " s" << nl;
    Info<< "End\n" << endl;
    return 0;
}

// ************************************************************************* //
