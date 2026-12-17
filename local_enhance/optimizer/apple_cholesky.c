#include <Accelerate/Accelerate.h>
#include <float.h>
#include <stdlib.h>

typedef struct {
    SparseOpaqueFactorization_Double value;
    int n;
} Factor;

Factor *thego_cholesky(int n, long *cols, int *rows, double *data, int *status) {
    Factor *factor = malloc(sizeof(*factor));
    if (!factor) {
        *status = -100;
        return NULL;
    }
    SparseMatrix_Double matrix = {
        .structure = {.rowCount=n, .columnCount=n, .columnStarts=cols, .rowIndices=rows,
                      .attributes={.kind=SparseSymmetric, .triangle=SparseLowerTriangle}, .blockSize=1},
        .data=data
    };
    SparseSymbolicFactorOptions symbolic = {
        .control=SparseDefaultControl, .orderMethod=SparseOrderMetis, .malloc=malloc, .free=free
    };
    SparseNumericFactorOptions numeric = {
        .control=SparseDefaultControl, .scalingMethod=SparseScalingDefault,
        .pivotTolerance=0.01, .zeroTolerance=1e-4 * DBL_EPSILON
    };
    factor->n = n;
    factor->value = SparseFactor(SparseFactorizationCholesky, matrix, symbolic, numeric);
    *status = factor->value.status;
    if (*status != SparseStatusOK) {
        SparseCleanup(factor->value);
        free(factor);
        return NULL;
    }
    return factor;
}

void thego_solve(Factor *factor, double *x) {
    DenseVector_Double vector = {.count=factor->n, .data=x};
    SparseSolve(factor->value, vector);
}

void thego_release(Factor *factor) {
    SparseCleanup(factor->value);
    free(factor);
}
