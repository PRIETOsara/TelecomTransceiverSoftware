
#cd /media/debian/sd 
./BBB_Config_pins_pru.sh

sudo config-pin P9_12 gpio 2>/dev/null || true
# Export GPIO 71 if it is not already exported
if [ ! -d /sys/class/gpio/gpio60 ]; then
    echo 75 > /sys/class/gpio/export
fi

sleep 0.2

# Configure as output
echo out > /sys/class/gpio/gpio60/direction


# Set to 0 first:
#echo 0 > /sys/class/gpio/gpio60/value
#sleep "5"
# Set default idle state
echo 1 > /sys/class/gpio/gpio60/value

#./BBB_Config_pins_pwm.sh

sleep "5"

./BBBsignalQuadrature