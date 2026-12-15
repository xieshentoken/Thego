// ---------------------------------------------------------------- inputs
Info<< "Reading design field vd\n" << endl;
volScalarField vd
(
    IOobject("vd", runTime.timeName(), mesh, IOobject::MUST_READ, IOobject::NO_WRITE),
    mesh
);

Info<< "Reading heat source qVol and frozen exterior data hExt, TrefExt, epsExt\n" << endl;
volScalarField qVol
(
    IOobject("qVol", runTime.timeName(), mesh, IOobject::MUST_READ, IOobject::NO_WRITE),
    mesh
);
volScalarField hExt
(
    IOobject("hExt", runTime.timeName(), mesh, IOobject::MUST_READ, IOobject::NO_WRITE),
    mesh
);
volScalarField TrefExt
(
    IOobject("TrefExt", runTime.timeName(), mesh, IOobject::MUST_READ, IOobject::NO_WRITE),
    mesh
);
volScalarField epsExt
(
    IOobject("epsExt", runTime.timeName(), mesh, IOobject::MUST_READ, IOobject::NO_WRITE),
    mesh
);

Info<< "Reading T and lambda (mixed patches required)\n" << endl;
volScalarField T
(
    IOobject("T", runTime.timeName(), mesh, IOobject::MUST_READ, IOobject::AUTO_WRITE),
    mesh
);
volScalarField lambda
(
    IOobject("lambda", runTime.timeName(), mesh, IOobject::MUST_READ, IOobject::AUTO_WRITE),
    mesh
);

// --------------------------------------------------------------- derived
const word zg(zeroGradientFvPatchScalarField::typeName);

volScalarField vdFilt
(
    IOobject("vdFilt", runTime.timeName(), mesh, IOobject::NO_READ, IOobject::AUTO_WRITE),
    mesh,
    dimensionedScalar("vdFilt", dimless, 0.0),
    zg
);
volScalarField vdPhys
(
    IOobject("vdPhys", runTime.timeName(), mesh, IOobject::NO_READ, IOobject::AUTO_WRITE),
    mesh,
    dimensionedScalar("vdPhys", dimless, 0.0),
    zg
);
volScalarField kappa
(
    IOobject("kappa", runTime.timeName(), mesh, IOobject::NO_READ, IOobject::AUTO_WRITE),
    mesh,
    dimensionedScalar("kappa", dimPower/dimLength/dimTemperature, kCu),
    zg
);
surfaceScalarField kappaf
(
    IOobject("kappaf", runTime.timeName(), mesh, IOobject::NO_READ, IOobject::NO_WRITE),
    mesh,
    dimensionedScalar("kappaf", dimPower/dimLength/dimTemperature, kCu)
);

// transient: rho cp / dt of the current step [W/m^3/K]; final temperature
volScalarField Cdt
(
    IOobject("Cdt", runTime.timeName(), mesh, IOobject::NO_READ, IOobject::NO_WRITE),
    mesh,
    dimensionedScalar("Cdt", dimPower/dimVolume/dimTemperature, 0.0),
    zg
);
volScalarField Tend
(
    IOobject("T_end", runTime.timeName(), mesh, IOobject::NO_READ, IOobject::NO_WRITE),
    T
);

// adjoint source (dT_KS/dT_i)/V_i  [1/m^3]
volScalarField ksSrc
(
    IOobject("ksSrc", runTime.timeName(), mesh, IOobject::NO_READ, IOobject::NO_WRITE),
    mesh,
    dimensionedScalar("ksSrc", dimless/dimVolume, 0.0),
    zg
);

// sensitivity work fields (dimensionless bookkeeping for the filter solves)
volScalarField sensSrcT
(
    IOobject("sensSrcT", runTime.timeName(), mesh, IOobject::NO_READ, IOobject::NO_WRITE),
    mesh, dimensionedScalar("sensSrcT", dimless, 0.0), zg
);
volScalarField sensSrcV
(
    IOobject("sensSrcV", runTime.timeName(), mesh, IOobject::NO_READ, IOobject::NO_WRITE),
    mesh, dimensionedScalar("sensSrcV", dimless, 0.0), zg
);
volScalarField sensFilt
(
    IOobject("sensFilt", runTime.timeName(), mesh, IOobject::NO_READ, IOobject::NO_WRITE),
    mesh, dimensionedScalar("sensFilt", dimless, 0.0), zg
);
volScalarField dTKSdvd
(
    IOobject("dTKSdvd", runTime.timeName(), mesh, IOobject::NO_READ, IOobject::AUTO_WRITE),
    mesh, dimensionedScalar("dTKSdvd", dimless, 0.0), zg
);
volScalarField dVdvd
(
    IOobject("dVdvd", runTime.timeName(), mesh, IOobject::NO_READ, IOobject::AUTO_WRITE),
    mesh, dimensionedScalar("dVdvd", dimless, 0.0), zg
);
