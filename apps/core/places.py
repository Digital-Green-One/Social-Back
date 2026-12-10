"""The cities people can pick, so "near me" can mean something (free text like "Dhanmondi, Dhaka" cannot be matched). A city is a choice;
the existing free-text `location` stays for the area ("Dhanmondi") and is never matched on its own."""
CITIES = ['Dhaka', 'Chittagong', 'Khulna', 'Rajshahi', 'Sylhet', 'Rangpur', 'Barisal', 'Mymensingh', 'Comilla', 'Gazipur', 'Narayanganj', 'Other']
