;; Herramientas para configurar el kernel sin compilarlo: las usan configure.sh y
;; update-linux.sh.  La versión de LLVM es la misma que la de channel/x260/linux.scm.
(specifications->manifest
 '("make" "gcc-toolchain" "flex" "bison" "bc" "perl" "elfutils" "openssl"
   "pkg-config" "clang@23" "lld@23" "llvm@23"))
