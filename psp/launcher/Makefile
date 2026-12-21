TARGET = vitactl_psp
OBJS = main.o
BUILD_PRX = 1
USE_KERNEL_LIBS = 1
CFLAGS = -O2 -G0 -Wall -Wextra -Werror
LIBS = -lpspsystemctrl_kernel
PRX_EXPORTS = exports.exp
PSPSDK = $(shell psp-config --pspsdk-path)
include $(PSPSDK)/lib/build.mak
