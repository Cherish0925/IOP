# IOP 0.17.3

Agent overviews now start with methods, platforms, instruments and running work; operation names and full descriptions are read when needed. `lab_context` uses this brief view even with an older service. HTTP and client defaults remain `summary`; `detail=brief` and `iop context --brief` select the shorter view.

Resource holds appear in the overview's next actions with the operation or monitor that caused them. Failed calls retain exception chains in `error_details`, including causes from independent Python workers. These details are read through `operation_result`, outside routine summaries, and stay with earlier attempts after continuation.

Independent workers preserve an unconfirmed change as such: it is not retried as an ordinary error, and readback remains available. Operating guidance distinguishes the experiment's changing target from quantities maintenance restores.

IOP Connect 1.11.3 includes the updated working method and guides.
