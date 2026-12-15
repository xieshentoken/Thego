// Write mesh geometry needed by the Python driver (serial only):
//   meshInfo/cells.dat          cx cy cz V zoneId     (OpenFOAM cell order)
//   meshInfo/patch_<name>.dat   cx cy cz nx ny nz magSf  (patch face order)
{
    if (Pstream::parRun())
    {
        FatalErrorInFunction
            << "-writeMeshInfo must be run in serial" << exit(FatalError);
    }
    const fileName dir(runTime.path()/"meshInfo");
    mkDir(dir);

    {
        OFstream os(dir/"cells.dat");
        os.precision(16);
        os  << "# cx cy cz V zoneId(1=chip,2=tim1,3=heatsink)" << nl;
        const vectorField& C = mesh.C().primitiveField();
        const scalarField& Vc = mesh.V();
        forAll(C, celli)
        {
            os  << C[celli].x() << ' ' << C[celli].y() << ' ' << C[celli].z()
                << ' ' << Vc[celli] << ' ' << zoneId[celli] << nl;
        }
    }

    forAll(mesh.boundary(), patchi)
    {
        const fvPatch& p = mesh.boundary()[patchi];
        OFstream os(dir/("patch_" + p.name() + ".dat"));
        os.precision(16);
        os  << "# cx cy cz nx ny nz magSf" << nl;
        const vectorField& Cf = p.Cf();
        const vectorField nf(p.nf());
        const scalarField& mS = p.magSf();
        forAll(Cf, i)
        {
            os  << Cf[i].x() << ' ' << Cf[i].y() << ' ' << Cf[i].z() << ' '
                << nf[i].x() << ' ' << nf[i].y() << ' ' << nf[i].z() << ' '
                << mS[i] << nl;
        }
    }
    Info<< "Wrote " << dir << endl;
}
