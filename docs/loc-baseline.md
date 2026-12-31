# Line count before Smash

The baseline for the Smash series (PRAX-106): `just loc` on the three repositories as they were before
they became one, with the golden tests of Smash 1/11 (PRAX-112) in. Each later Smash ticket gives its
count against this one.

```
            code and config   tests   docs  boilerplate   total   binary files
northworld            6,161   1,793  1,118          760   9,832    10 (919 KB)
rookery               5,448   7,764    298          757  14,267     4 (108 KB)
wuji                  1,932   1,392    232          879   4,435       0 (0 KB)
----------  ---------------  ------  -----  -----------  ------  -------------
total                13,541  10,949  1,648        2,396  28,534  14 (1,028 KB)
```

Made with `just loc rookery=../AgentHostRookery wuji=../wuji`, with AgentHostRookery at `c58f958`
(its `smash` branch) and wuji `ea1e8cf` (its `main`). Rookery's tests include its golden files, 1967 lines in
`tests/golden/`. Binary files (fonts, images, the PDF) have no lines; they are counted apart.
