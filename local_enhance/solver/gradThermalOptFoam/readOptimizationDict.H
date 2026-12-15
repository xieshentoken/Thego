// Read system/optimizationDict (written by optimizer/openfoam_backend.py)

IOdictionary optDict
(
    IOobject
    (
        "optimizationDict",
        runTime.system(),
        mesh,
        IOobject::MUST_READ,
        IOobject::NO_WRITE
    )
);

const scalar kCu = readScalar(optDict.lookup("kCu"));
const scalar kChip = readScalar(optDict.lookup("kChip"));
const scalar kTim = readScalar(optDict.lookup("kTim"));
const scalar vMax = readScalar(optDict.lookup("vMax"));
const bool separateCompositeLimit = optDict.found("compositeMax");
const scalar compositeMax = optDict.lookupOrDefault<scalar>("compositeMax", vMax);
if (separateCompositeLimit && !(compositeMax >= 0 && compositeMax < 1 &&
                                (vMax == 1 || vMax == compositeMax)))
{
    FatalErrorInFunction << "Invalid compositeMax and vMax combination" << exit(FatalError);
}

// composite properties of the heat-sink material as tables over v
HermiteTable kappaTab, capTab;
kappaTab.read(optDict.subDict("kappaTable"), "kappaTable");
capTab.read(optDict.subDict("capacityTable"), "capacityTable");
if (vMax == 1.0 && !(kappaTab.hasPureDiamond && capTab.hasPureDiamond))
{
    FatalErrorInFunction << "100 vol% requires pureDiamond values for conductivity and capacity"
        << exit(FatalError);
}

// transient analysis (Backward Euler on the given step end times)
const Switch transient(optDict.lookupOrDefault<Switch>("transient", false));
scalarList times, powerScale;
bool steadyStart = false;
scalar TInit = 300.0, baselineScale = 0.0, ksTimeScale = 1.0, ksWindowStart = 0.0;
scalar rhoCpChip = 0.0, rhoCpTim = 0.0;
if (transient)
{
    times = scalarList(optDict.lookup("times"));
    powerScale = scalarList(optDict.lookup("powerScale"));
    steadyStart = Switch(optDict.lookup("steadyStart"));
    TInit = readScalar(optDict.lookup("TInit"));
    baselineScale = readScalar(optDict.lookup("baselineScale"));
    ksTimeScale = readScalar(optDict.lookup("ksTimeScale"));
    ksWindowStart = readScalar(optDict.lookup("ksWindowStart"));
    rhoCpChip = readScalar(optDict.lookup("rhoCpChip"));
    rhoCpTim = readScalar(optDict.lookup("rhoCpTim"));
    for (label n = 1; n < times.size(); ++n)
    {
        if (times[n] <= times[n-1])
        {
            FatalErrorInFunction << "times must be strictly increasing" << exit(FatalError);
        }
    }
}

const Switch applyFilter(optDict.lookup("applyFilter"));
const scalar filterRadius = readScalar(optDict.lookup("filterRadius"));

const dictionary& projDict = optDict.subDict("projection");
const Switch projActive(projDict.lookup("active"));
const scalar projBeta = readScalar(projDict.lookup("beta"));
const scalar projEta = readScalar(projDict.lookup("eta"));
const scalarList projLevels(projDict.lookup("levels"));
if (projActive && (projLevels.empty() || projBeta <= 0))
{
    FatalErrorInFunction
        << "projection needs at least one level and beta > 0" << exit(FatalError);
}

const scalar ksBeta = readScalar(optDict.lookup("ksBeta"));
// "sum": classic KS, upper bound of max T (T_max <= T_KS); "mean": volume-averaged, lower bound
const word ksForm(optDict.lookup("ksForm"));
if (ksForm != "sum" && ksForm != "mean")
{
    FatalErrorInFunction
        << "ksForm must be sum or mean, got " << ksForm << exit(FatalError);
}
const bool ksSum = (ksForm == "sum");
const scalar TAmb = readScalar(optDict.lookup("TAmb"));
const Switch computeAdjoint(optDict.lookup("computeAdjoint"));
const scalar nonlinearTol = readScalar(optDict.lookup("nonlinearTol"));
const label maxNonlinearIter = readLabel(optDict.lookup("maxNonlinearIter"));

scalar kVmax, dkVmax;
kappaTab.eval(vMax, kVmax, dkVmax);

Info<< "optimizationDict: kCu " << kCu
    << ", kappa(vMax) " << kVmax
    << ", " << (transient ? "transient" : "steady")
    << ", filter " << (applyFilter ? "on" : "off") << " r = " << filterRadius
    << ", projection " << (projActive ? "on" : "off") << " beta = " << projBeta
    << ", ksBeta " << ksBeta << " (" << ksForm << " form)" << nl << endl;
