// Coupled thermal patches can request designAlpha during startup.
// Keep it registered before the matrix and runtime function objects are created.
PtrList<volScalarField> designAlphaFields(solidRegions.size());
forAll(solidRegions, i)
{
    fvMesh& mesh = solidRegions[i];
    IOobject io
    (
        "designAlpha",
        runTime.timeName(),
        mesh,
        IOobject::READ_IF_PRESENT,
        IOobject::NO_WRITE
    );
    if (io.typeHeaderOk<volScalarField>(true))
    {
        designAlphaFields.set(i, new volScalarField(io, mesh));
        Info<< "Registered designAlpha for " << mesh.name() << nl;
    }
}
